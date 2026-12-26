#!/usr/bin/env python3
"""nvidia-panel-monitor: live NVIDIA GPU monitor for the XFCE4 panel.

Modes:
  (no flags)   tray / panel indicator (AyatanaAppIndicator3 or AppIndicator3 + GTK 3)
  --status     print a plain-text summary and exit
  --genmon     print xfce4-genmon-plugin XML and exit
  --open-monitor  open a terminal running nvtop (or watch nvidia-smi) and exit

Metrics come from nvidia-smi. No root required.
"""

import argparse
import csv
import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from xml.sax.saxutils import escape as xml_escape

APP_ID = "nvidia-panel-monitor"
APP_NAME = "NVIDIA GPU Monitor"
VERSION = "1.3.0"

HOME = os.path.expanduser("~")
CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), APP_ID)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), APP_ID)
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
LOCK_PATH = os.path.join(RUNTIME_DIR, f"{APP_ID}-{os.getuid()}.lock")
LOG_PATH = "/tmp/nvidia-panel-monitor.log"

DEFAULT_CONFIG = {
    "refresh_seconds": 2,
    "label_format": "{util}% {temp}°C {mem_used_gib}G",
    "multi_gpu_label": "all",          # all | primary | summary
    "show_label": True,
    "warn_temp_c": 60,
    "crit_temp_c": 80,
    "warn_util_pct": 60,
    "crit_util_pct": 90,
    "max_processes": 8,
    "terminal": "",
    "nvidia_smi": "nvidia-smi",
}

REFRESH_CHOICES = [1, 2, 5, 10]

GPU_FIELDS = [
    "index", "uuid", "name", "utilization.gpu", "utilization.memory",
    "memory.used", "memory.total", "temperature.gpu",
    "power.draw", "power.limit", "fan.speed",
]


# --------------------------------------------------------------------------- utils

def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        with open(LOG_PATH, "a") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    try:
        sys.stderr.write(line + "\n")
    except Exception:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH) as fh:
            user = json.load(fh)
        if isinstance(user, dict):
            cfg.update({k: v for k, v in user.items() if k in DEFAULT_CONFIG})
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log(f"config: could not read {CONFIG_PATH}: {exc}; using defaults")
    try:
        cfg["refresh_seconds"] = max(1, int(float(cfg["refresh_seconds"])))
    except (TypeError, ValueError):
        cfg["refresh_seconds"] = DEFAULT_CONFIG["refresh_seconds"]
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        existing = {}
        try:
            with open(CONFIG_PATH) as fh:
                existing = json.load(fh) or {}
        except (OSError, ValueError):
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        existing.update({k: cfg[k] for k in DEFAULT_CONFIG if k in cfg})
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(existing, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, CONFIG_PATH)
    except OSError as exc:
        log(f"config: could not save {CONFIG_PATH}: {exc}")


def to_float(value):
    if value is None:
        return None
    v = str(value).strip()
    if not v or v.startswith("[") or v.upper() in ("N/A", "NA", "NOT SUPPORTED", "UNKNOWN ERROR"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def fmt_int(v, suffix=""):
    return "—" if v is None else f"{int(round(v))}{suffix}"


def fmt_num(v, digits=0, suffix=""):
    if v is None:
        return "—"
    return f"{v:.{digits}f}{suffix}"


def mib_to_gib(mib):
    return None if mib is None else mib / 1024.0


def fmt_gib(mib, digits=1):
    g = mib_to_gib(mib)
    return "—" if g is None else f"{g:.{digits}f}"


def short_proc_name(path):
    path = (path or "").strip()
    if not path:
        return "?"
    base = os.path.basename(path)
    return base or path


# --------------------------------------------------------------------------- nvidia-smi

class Gpu:
    def __init__(self, row):
        self.index = int(to_float(row.get("index")) or 0)
        self.uuid = (row.get("uuid") or "").strip()
        self.name = (row.get("name") or "NVIDIA GPU").strip()
        self.util = to_float(row.get("utilization.gpu"))
        self.mem_util = to_float(row.get("utilization.memory"))
        self.mem_used = to_float(row.get("memory.used"))      # MiB
        self.mem_total = to_float(row.get("memory.total"))    # MiB
        self.temp = to_float(row.get("temperature.gpu"))
        self.power = to_float(row.get("power.draw"))
        self.power_limit = to_float(row.get("power.limit"))
        self.fan = to_float(row.get("fan.speed"))
        self.processes = []  # list of dict(pid, name, mem_mib, kind)


class Snapshot:
    def __init__(self):
        self.gpus = []
        self.error = None
        self.timestamp = time.time()

    @property
    def ok(self):
        return self.error is None and bool(self.gpus)


def run_smi(cfg, args, timeout=8):
    exe = cfg.get("nvidia_smi") or "nvidia-smi"
    cmd = [exe] + args
    proc = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        text=True, env=dict(os.environ, LC_ALL="C"),
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(msg[0] if msg else f"nvidia-smi exited with {proc.returncode}")
    return proc.stdout


def parse_csv(text):
    rows = []
    for row in csv.reader(io.StringIO(text), skipinitialspace=True):
        if row and any(c.strip() for c in row):
            rows.append([c.strip() for c in row])
    return rows


def query_processes(cfg, gpus):
    """Collect GPU processes (compute + graphics). Falls back gracefully."""
    by_uuid = {g.uuid: g for g in gpus}
    by_index = {g.index: g for g in gpus}
    found = []  # (gpu, pid, name, mem, kind)
    seen = set()

    for query, kind in (("compute-apps", "C"), ("graphics-apps", "G")):
        try:
            out = run_smi(cfg, [f"--query-{query}=gpu_uuid,pid,process_name,used_gpu_memory",
                               "--format=csv,noheader,nounits"])
        except Exception:
            # very old drivers may not know gpu_uuid / graphics-apps
            try:
                out = run_smi(cfg, [f"--query-{query}=pid,process_name,used_gpu_memory",
                                   "--format=csv,noheader,nounits"])
            except Exception:
                continue
            if len(gpus) == 1:
                for row in parse_csv(out):
                    if len(row) >= 3:
                        found.append((gpus[0], row[0], row[1], to_float(row[2]), kind))
            continue
        for row in parse_csv(out):
            if len(row) >= 4 and row[0] in by_uuid:
                found.append((by_uuid[row[0]], row[1], row[2], to_float(row[3]), kind))

    for gpu, pid, name, mem, kind in found:
        key = (gpu.index, pid)
        if key in seen:
            continue
        seen.add(key)
        gpu.processes.append({"pid": pid, "name": short_proc_name(name), "path": name,
                              "mem": mem, "kind": kind})
    for g in gpus:
        g.processes.sort(key=lambda p: -(p["mem"] or 0))
    del by_index


def query_snapshot(cfg):
    snap = Snapshot()
    try:
        out = run_smi(cfg, ["--query-gpu=" + ",".join(GPU_FIELDS), "--format=csv,noheader,nounits"])
        for row in parse_csv(out):
            if len(row) < len(GPU_FIELDS):
                row = row + [""] * (len(GPU_FIELDS) - len(row))
            snap.gpus.append(Gpu(dict(zip(GPU_FIELDS, row))))
        if not snap.gpus:
            snap.error = "nvidia-smi reported no GPUs"
            return snap
        try:
            query_processes(cfg, snap.gpus)
        except Exception as exc:  # process list is optional
            log(f"processes: {exc}")
    except FileNotFoundError:
        snap.error = "nvidia-smi not found"
    except subprocess.TimeoutExpired:
        snap.error = "nvidia-smi timed out"
    except Exception as exc:
        snap.error = str(exc) or exc.__class__.__name__
    return snap


# --------------------------------------------------------------------------- presentation

LEVELS = {"green": 0, "yellow": 1, "red": 2, "gray": -1}


def gpu_level(gpu, cfg):
    level = "green"
    t, u = gpu.temp, gpu.util
    if t is not None:
        if t >= cfg["crit_temp_c"]:
            level = "red"
        elif t >= cfg["warn_temp_c"]:
            level = "yellow"
    if u is not None and level != "red":
        if u >= cfg["crit_util_pct"]:
            level = "red"
        elif u >= cfg["warn_util_pct"] and level == "green":
            level = "yellow"
    return level


def overall_level(snap, cfg):
    if not snap.ok:
        return "gray"
    worst = "green"
    for g in snap.gpus:
        lv = gpu_level(g, cfg)
        if LEVELS[lv] > LEVELS[worst]:
            worst = lv
    return worst


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def gpu_label_fields(g):
    return _SafeDict(
        index=g.index,
        name=g.name,
        util="—" if g.util is None else str(int(round(g.util))),
        mem_util="—" if g.mem_util is None else str(int(round(g.mem_util))),
        temp="—" if g.temp is None else str(int(round(g.temp))),
        mem_used_gib=fmt_gib(g.mem_used),
        mem_total_gib=fmt_gib(g.mem_total, 0),
        mem_used_mib=fmt_int(g.mem_used),
        power="—" if g.power is None else str(int(round(g.power))),
        fan="—" if g.fan is None else str(int(round(g.fan))),
    )


def format_gpu_label(g, cfg):
    try:
        return str(cfg["label_format"]).format_map(gpu_label_fields(g))
    except Exception:
        return DEFAULT_CONFIG["label_format"].format_map(gpu_label_fields(g))


def summary_gpu(gpus):
    """Combined pseudo-GPU: max util/temp, summed memory and power."""
    s = Gpu({"index": 0, "name": f"{len(gpus)} GPUs"})
    utils = [g.util for g in gpus if g.util is not None]
    temps = [g.temp for g in gpus if g.temp is not None]
    used = [g.mem_used for g in gpus if g.mem_used is not None]
    total = [g.mem_total for g in gpus if g.mem_total is not None]
    powers = [g.power for g in gpus if g.power is not None]
    s.util = max(utils) if utils else None
    s.temp = max(temps) if temps else None
    s.mem_used = sum(used) if used else None
    s.mem_total = sum(total) if total else None
    s.power = sum(powers) if powers else None
    return s


def panel_label(snap, cfg):
    if not snap.ok:
        return "GPU ?"
    gpus = snap.gpus
    if len(gpus) == 1:
        return format_gpu_label(gpus[0], cfg)
    mode = cfg.get("multi_gpu_label", "all")
    if mode == "primary":
        return "G0 " + format_gpu_label(gpus[0], cfg)
    if mode == "summary":
        return f"{len(gpus)}x " + format_gpu_label(summary_gpu(gpus), cfg)
    return " | ".join(f"G{g.index} " + format_gpu_label(g, cfg) for g in gpus)


def label_guide(snap, cfg):
    """Widest typical label, so the panel does not jump as numbers change."""
    wide = "100% 100°C 88.8G"
    n = len(snap.gpus) if snap.ok else 1
    mode = cfg.get("multi_gpu_label", "all")
    if n > 1 and mode == "all":
        return " | ".join(f"G{i} {wide}" for i in range(n))
    if n > 1:
        return f"{n}x {wide}"
    return wide


def gpu_detail_lines(g):
    mem = f"{fmt_gib(g.mem_used)} / {fmt_gib(g.mem_total)} GiB"
    if g.mem_used is not None and g.mem_total:
        mem += f" ({int(round(100.0 * g.mem_used / g.mem_total))}%)"
    power = f"{fmt_num(g.power, 1)} / {fmt_num(g.power_limit, 0)} W"
    return [
        f"GPU Utilization: {fmt_int(g.util, '%')}",
        f"Memory Utilization: {fmt_int(g.mem_util, '%')}",
        f"VRAM: {mem}",
        f"Temperature: {fmt_int(g.temp, '°C')}",
        f"Power: {power}",
        f"Fan Speed: {fmt_int(g.fan, '%')}",
    ]


def process_lines(g, cfg):
    if not g.processes:
        return ["No active GPU processes"]
    limit = int(cfg.get("max_processes") or 8)
    lines = []
    for p in g.processes[:limit]:
        mem = "" if p["mem"] is None else f"  {fmt_int(p['mem'])} MiB"
        kind = {"C": " (compute)", "G": " (graphics)"}.get(p.get("kind") or "", "")
        lines.append(f"{p['pid']}  {p['name']}{mem}{kind}")
    extra = len(g.processes) - limit
    if extra > 0:
        lines.append(f"… and {extra} more")
    return lines


def tooltip_text(snap, cfg):
    if not snap.ok:
        return f"{APP_NAME}\n{snap.error or 'No data'}"
    parts = []
    for g in snap.gpus:
        head = g.name if len(snap.gpus) == 1 else f"GPU {g.index}: {g.name}"
        parts.append("\n".join([head] + gpu_detail_lines(g)))
    return "\n\n".join(parts)


def status_text(snap, cfg):
    if not snap.ok:
        return f"{APP_NAME}: {snap.error or 'no data'}"
    out = []
    for g in snap.gpus:
        out.append(f"GPU {g.index}: {g.name}")
        for line in gpu_detail_lines(g):
            out.append("  " + line)
        out.append("  Processes:")
        for line in process_lines(g, cfg):
            out.append("    " + line)
    out.append(f"Panel label: {panel_label(snap, cfg)}   (icon: {overall_level(snap, cfg)})")
    return "\n".join(out)


def genmon_xml(snap, cfg):
    level = overall_level(snap, cfg)
    icon = find_icon(level, prefer_png=True)
    text = xml_escape(panel_label(snap, cfg))
    tool = xml_escape(tooltip_text(snap, cfg))
    click = xml_escape(os.path.join(HOME, ".local", "bin", APP_ID) + " --open-monitor")
    lines = ["<txt>" + text + "</txt>"]
    if icon:
        lines.append("<img>" + xml_escape(icon) + "</img>")
    lines.append("<tool>" + tool + "</tool>")
    lines.append("<txtclick>" + click + "</txtclick>")
    lines.append("<iconclick>" + click + "</iconclick>")
    return "\n".join(lines)


def icon_dirs():
    here = os.path.dirname(os.path.realpath(__file__))
    return [
        os.path.join(DATA_DIR, "icons"),
        os.path.join(here, "icons"),
        os.path.join(os.path.dirname(here), "icons"),
        os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")),
                     "icons", "hicolor", "scalable", "apps"),
    ]


def find_icon(level, prefer_png=False):
    names = ([f"{APP_ID}-{level}.png", f"{APP_ID}-{level}.svg"] if prefer_png
             else [f"{APP_ID}-{level}.svg", f"{APP_ID}-{level}.png"])
    for d in icon_dirs():
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return None


# --------------------------------------------------------------------------- live monitor window

def find_terminal(cfg):
    forced = (cfg.get("terminal") or "").strip()
    if forced and shutil.which(forced):
        return forced
    for t in ("xfce4-terminal", "gnome-terminal", "mate-terminal", "konsole", "lxterminal", "xterm"):
        if shutil.which(t):
            return t
    return None


def open_live_monitor(cfg):
    term = find_terminal(cfg)
    if shutil.which("nvtop"):
        inner = ["nvtop"]
    elif shutil.which("btop") and os.environ.get("NPM_PREFER_BTOP"):
        inner = ["btop"]
    else:
        smi = cfg.get("nvidia_smi") or "nvidia-smi"
        inner = ["watch", "-n", "1", "-c", smi] if shutil.which("watch") else [smi, "-l", "1"]
    if not term:
        log("open-monitor: no terminal emulator found")
        return False
    title = "NVIDIA GPU Monitor"
    if term in ("xfce4-terminal", "lxterminal"):
        cmd = [term, "--title", title, "-x"] + inner
    elif term == "gnome-terminal" or term == "mate-terminal":
        cmd = [term, "--title", title, "--"] + inner
    elif term == "konsole":
        cmd = [term, "-p", f"tabtitle={title}", "-e"] + inner
    else:
        cmd = [term, "-T", title, "-e"] + inner
    try:
        subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError as exc:
        log(f"open-monitor: {exc}")
        return False


# --------------------------------------------------------------------------- indicator UI

def run_indicator(cfg):
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, GLib

    indicator_mod = None
    for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(ns, "0.1")
            indicator_mod = __import__("gi.repository", fromlist=[ns])
            indicator_mod = getattr(indicator_mod, ns)
            break
        except (ValueError, ImportError):
            indicator_mod = None

    lock_fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another instance is already running; exiting")
        return 0
    lock_fh.write(str(os.getpid()))
    lock_fh.flush()

    app = MonitorApp(cfg, Gtk, GLib, indicator_mod)
    app.start()
    return 0


class MonitorApp:
    def __init__(self, cfg, Gtk, GLib, indicator_mod):
        self.cfg = cfg
        self.Gtk = Gtk
        self.GLib = GLib
        self.indicator_mod = indicator_mod
        self.snapshot = Snapshot()
        self.snapshot.error = "Loading…"
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = None
        self.menu_open = False
        self.menu_dirty = False
        self.indicator = None
        self.status_icon = None
        self.current_level = None
        self.menu = None

    # ---- lifecycle
    def start(self):
        Gtk, GLib = self.Gtk, self.GLib
        self.menu = Gtk.Menu()
        self.menu.connect("show", self._on_menu_show)
        self.menu.connect("hide", self._on_menu_hide)
        icon = find_icon("gray") or find_icon("green")
        if self.indicator_mod is not None:
            IM = self.indicator_mod
            self.indicator = IM.Indicator.new(APP_ID, icon or "video-display",
                                              IM.IndicatorCategory.HARDWARE)
            icon_dir = os.path.dirname(icon) if icon else None
            if icon_dir:
                try:
                    self.indicator.set_icon_theme_path(icon_dir)
                except Exception:
                    pass
            self.indicator.set_status(IM.IndicatorStatus.ACTIVE)
            self.indicator.set_menu(self.menu)
            try:
                self.indicator.set_title(APP_NAME)
            except Exception:
                pass
        else:
            self.status_icon = Gtk.StatusIcon()
            if icon:
                self.status_icon.set_from_file(icon)
            self.status_icon.set_visible(True)
            self.status_icon.connect("popup-menu", self._on_status_popup)
            log("AppIndicator not available; using Gtk.StatusIcon")

        self.rebuild_menu()
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.quit)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self.quit)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGHUP, self.reload_config)

        self.thread = threading.Thread(target=self._poll_loop, name="nvidia-smi-poll", daemon=True)
        self.thread.start()
        log(f"started pid {os.getpid()} (refresh {self.cfg['refresh_seconds']}s, "
            f"backend {'indicator' if self.indicator else 'statusicon'})")
        Gtk.main()

    def quit(self, *_):
        self.stop.set()
        self.wake.set()
        log("quitting")
        self.Gtk.main_quit()
        return False

    def reload_config(self, *_):
        self.cfg = load_config()
        self.wake.set()
        return True

    # ---- polling (background thread)
    def _poll_loop(self):
        while not self.stop.is_set():
            snap = query_snapshot(self.cfg)
            if snap.error and snap.error != self.snapshot.error:
                log(f"nvidia-smi: {snap.error}")
            self.GLib.idle_add(self._apply_snapshot, snap)
            self.wake.wait(self.cfg["refresh_seconds"])
            self.wake.clear()

    def refresh_now(self, *_):
        self.wake.set()

    # ---- UI updates (main thread)
    def _apply_snapshot(self, snap):
        self.snapshot = snap
        self.update_icon_and_label()
        if self.menu_open:
            self.menu_dirty = True
        else:
            self.rebuild_menu()
        return False

    def update_icon_and_label(self):
        snap, cfg = self.snapshot, self.cfg
        level = overall_level(snap, cfg)
        icon = find_icon(level)
        if self.indicator is not None:
            if icon and level != self.current_level:
                try:
                    self.indicator.set_icon_full(icon, f"GPU {level}")
                except Exception as exc:
                    log(f"icon: {exc}")
            if cfg.get("show_label", True):
                try:
                    self.indicator.set_label(panel_label(snap, cfg), label_guide(snap, cfg))
                except Exception as exc:
                    log(f"label: {exc}")
            else:
                try:
                    self.indicator.set_label("", "")
                except Exception:
                    pass
        elif self.status_icon is not None:
            if icon and level != self.current_level:
                self.status_icon.set_from_file(icon)
            self.status_icon.set_tooltip_text(tooltip_text(snap, cfg))
        self.current_level = level

    def _on_status_popup(self, icon, button, activate_time):
        self.menu.show_all()
        self.menu.popup(None, None, self.Gtk.StatusIcon.position_menu, icon, button, activate_time)

    def _on_menu_show(self, *_):
        self.menu_open = True

    def _on_menu_hide(self, *_):
        self.menu_open = False
        if self.menu_dirty:
            self.menu_dirty = False
            self.GLib.idle_add(self._rebuild_later)

    def _rebuild_later(self):
        if not self.menu_open:
            self.rebuild_menu()
        else:
            self.menu_dirty = True
        return False

    def _item(self, text, bold=False, sensitive=False):
        Gtk = self.Gtk
        item = Gtk.MenuItem()
        label = Gtk.Label(xalign=0.0)
        if bold:
            label.set_markup("<b>" + self.GLib.markup_escape_text(text) + "</b>")
        else:
            label.set_text(text)
        item.add(label)
        item.set_sensitive(sensitive)
        return item

    def rebuild_menu(self):
        Gtk = self.Gtk
        menu = self.menu
        for child in menu.get_children():
            menu.remove(child)
            child.destroy()
        snap, cfg = self.snapshot, self.cfg

        if not snap.ok:
            menu.append(self._item(APP_NAME, bold=True))
            menu.append(self._item(snap.error or "No data"))
        else:
            multi = len(snap.gpus) > 1
            for n, g in enumerate(snap.gpus):
                if n:
                    menu.append(Gtk.SeparatorMenuItem())
                title = f"GPU {g.index}: {g.name}" if multi else g.name
                menu.append(self._item(title, bold=True))
                for line in gpu_detail_lines(g):
                    menu.append(self._item("   " + line))
                menu.append(self._item("   GPU Processes:", bold=False))
                for line in process_lines(g, cfg):
                    menu.append(self._item("      " + line))

        menu.append(Gtk.SeparatorMenuItem())
        live = Gtk.MenuItem(label="Open Live Monitor")
        live.connect("activate", lambda *_: open_live_monitor(self.cfg))
        menu.append(live)

        rate_item = Gtk.MenuItem(label="Refresh Rate")
        submenu = Gtk.Menu()
        group = None
        current = int(cfg["refresh_seconds"])
        choices = list(REFRESH_CHOICES)
        if current not in choices:
            choices.append(current)
            choices.sort()
        for secs in choices:
            ri = Gtk.RadioMenuItem.new_with_label(group, f"{secs} s")
            group = ri.get_group()
            if secs == current:
                ri.set_active(True)
            ri.connect("toggled", self._on_rate_toggled, secs)
            submenu.append(ri)
        rate_item.set_submenu(submenu)
        menu.append(rate_item)

        refresh = Gtk.MenuItem(label="Refresh Now")
        refresh.connect("activate", self.refresh_now)
        menu.append(refresh)

        menu.append(Gtk.SeparatorMenuItem())
        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", self.quit)
        menu.append(quit_item)
        menu.show_all()

    def _on_rate_toggled(self, item, secs):
        if not item.get_active() or int(self.cfg["refresh_seconds"]) == secs:
            return
        self.cfg["refresh_seconds"] = secs
        save_config(self.cfg)
        self.wake.set()
        log(f"refresh rate set to {secs}s")


# --------------------------------------------------------------------------- main


# --------------------------------------------------------------------------- panel-2 histogram widget (genmon)

HISTORY_PATH = "/tmp/nvidia-panel-monitor-history.json"
GRAPH_PATH = "/tmp/nvidia-panel-monitor-graph.png"
HISTORY_LOCK = "/tmp/nvidia-panel-monitor-history.lock"

# Styled after the panel-2 monitors on adam-server (panel size 50, Adwaita-dark):
# netload bars use rgb(255,79,0) in / rgb(255,229,0) out.
GRAPH_DEFAULTS = {
    "graph_height": 42,
    "graph_width": 122,          # total image width in px (two boxes + gap + padding + frame)
    "graph_box_width": 0,        # width of each histogram box; 0 = derive from graph_width
    "graph_gap": 4,              # gap between the two boxes
    "graph_samples": 0,          # 0 = one sample per bar_width px of the box
    "graph_bar_width": 1,
    "graph_background": "#1c1c1c",
    "graph_border": "#5a5a5a",
    "graph_gpu_color": "#ff4f00",
    "graph_vram_color": "#ffe500",
    "graph_labels": True,
    "graph_font_size": 9,         # label font size in px (was 9, auto-shrunk to 8 to fit 100%)
    "graph_gpu_index": 0,
}


def graph_cfg():
    g = dict(GRAPH_DEFAULTS)
    try:
        with open(CONFIG_PATH) as fh:
            user = json.load(fh)
        if isinstance(user, dict):
            g.update({k: user[k] for k in GRAPH_DEFAULTS if k in user})
    except (OSError, ValueError):
        pass
    for k in ("graph_height", "graph_samples", "graph_bar_width", "graph_gpu_index",
              "graph_width", "graph_box_width", "graph_gap", "graph_font_size"):
        try:
            g[k] = int(g[k])
        except (TypeError, ValueError):
            g[k] = GRAPH_DEFAULTS[k]
    g["graph_height"] = max(16, min(200, g["graph_height"]))
    g["graph_samples"] = 0 if g["graph_samples"] <= 0 else max(8, min(240, g["graph_samples"]))
    g["graph_width"] = max(40, min(1200, g["graph_width"]))
    g["graph_box_width"] = 0 if g["graph_box_width"] <= 0 else max(16, min(600, g["graph_box_width"]))
    g["graph_gap"] = max(0, min(40, g["graph_gap"]))
    g["graph_font_size"] = max(5, min(40, g["graph_font_size"]))
    g["graph_bar_width"] = max(1, min(8, g["graph_bar_width"]))
    return g


def _hex(color, fallback):
    c = str(color or "").strip()
    if len(c) == 7 and c[0] == "#":
        try:
            return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) + (255,)
        except ValueError:
            pass
    return _hex(fallback, "#000000") if fallback != "#000000" else (0, 0, 0, 255)


def pick_gpu(snap, g):
    if not snap.ok:
        return None
    for gpu in snap.gpus:
        if gpu.index == g["graph_gpu_index"]:
            return gpu
    return snap.gpus[0]


def vram_pct(gpu):
    if gpu is None or gpu.mem_used is None or not gpu.mem_total:
        return None
    return 100.0 * gpu.mem_used / gpu.mem_total


def update_history(sample, keep):
    """Append one sample to the rolling history (locked, atomic write)."""
    hist = []
    try:
        lock = open(HISTORY_LOCK, "a+")
    except OSError:
        lock = None
    try:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(HISTORY_PATH) as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("samples"), list):
                hist = [x for x in data["samples"] if isinstance(x, dict)]
        except (OSError, ValueError):
            hist = []
        if sample is not None:
            hist.append(sample)
        hist = hist[-max(keep, 240):]
        tmp = f"{HISTORY_PATH}.{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump({"samples": hist}, fh)
        os.replace(tmp, HISTORY_PATH)
    except OSError as exc:
        log(f"history: {exc}")
    finally:
        if lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            except OSError:
                pass
            lock.close()
    return hist[-keep:]


def _font(size):
    from PIL import ImageFont
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_graph(hist, gpu, g, path=GRAPH_PATH):
    """Two side-by-side scrolling histograms (GPU % and VRAM %), drawn with Pillow."""
    from PIL import Image, ImageDraw

    H = g["graph_height"]
    labels = bool(g.get("graph_labels", True))
    bg = _hex(g["graph_background"], GRAPH_DEFAULTS["graph_background"])
    border = _hex(g["graph_border"], GRAPH_DEFAULTS["graph_border"])
    c_gpu = _hex(g["graph_gpu_color"], GRAPH_DEFAULTS["graph_gpu_color"])
    c_vram = _hex(g["graph_vram_color"], GRAPH_DEFAULTS["graph_vram_color"])

    pad = 2
    label_h = max(11, g["graph_font_size"] + 3) if labels else 0
    plot_top = 1 + pad + label_h
    plot_bottom = H - 2 - pad
    plot_h = plot_bottom - plot_top + 1
    gap = g["graph_gap"]
    if g["graph_box_width"] > 0:
        gw = g["graph_box_width"]
        W = 1 + pad + gw + gap + gw + pad + 1
    else:
        W = g["graph_width"]
        gw = max(8, (W - 2 - 2 * pad - gap) // 2)
    bw = g["graph_bar_width"]
    n = g["graph_samples"] or max(8, gw // bw)
    if n * bw > gw:                  # too many samples for the box: thin the bars
        bw = max(1, gw // n)
        n = max(1, min(n, gw // bw))

    img = Image.new("RGBA", (W, H), bg)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W - 1, H - 1], outline=border)

    x_left = 1 + pad
    x_right = x_left + gw + gap

    def grid(x0):
        mid = plot_bottom - int(round(plot_h * 0.5))
        for x in range(x0, x0 + gw, 3):
            d.point((x, mid), fill=(90, 90, 90, 255))
        d.line([x0, plot_bottom, x0 + gw - 1, plot_bottom], fill=(70, 70, 70, 255))

    def bars(x0, key, color):
        vals = hist[-n:]
        offset = n - len(vals)
        span = n + offset
        for i, smp in enumerate(vals):
            v = smp.get(key)
            if v is None:
                continue
            v = max(0.0, min(100.0, float(v)))
            h = int(round(plot_h * v / 100.0))
            if v > 0 and h == 0:
                h = 1
            if h <= 0:
                continue
            j = offset + i
            xa = x0 + (j * gw) // n
            xb = x0 + ((j + 1) * gw) // n - 1
            d.rectangle([xa, plot_bottom - h + 1, max(xa, xb), plot_bottom], fill=color)
        del span

    grid(x_left)
    grid(x_right)
    bars(x_left, "util", c_gpu)
    bars(x_right, "vram", c_vram)

    if labels:
        util = None if gpu is None else gpu.util
        vp = vram_pct(gpu)
        lt = "GPU" + ("" if util is None else f" {int(round(util))}%")
        rt = "VRAM" + ("" if vp is None else f" {int(round(vp))}%")
        # Each label uses graph_font_size, shrinking only if that label itself
        # would not fit its box (so e.g. "VRAM 100%" never clips).
        base = g["graph_font_size"]

        def fit_font(text):
            size = base
            f = _font(size)
            while size > 5 and f.getlength(text) > gw:
                size -= 1
                f = _font(size)
            return f

        fl, fr = fit_font(lt), fit_font(rt)
        # vertically center the labels in the label band (top border .. plot_top)
        def label_y(f):
            asc, desc = f.getmetrics()
            band_bottom = plot_top - 1
            return max(0, (band_bottom - (asc + desc)) // 2 + 1)

        d.text((x_left, label_y(fl)), lt, font=fl, fill=c_gpu)
        d.text((x_right, label_y(fr)), rt, font=fr, fill=c_vram)

    if gpu is None:
        f = _font(9)
        d.text((x_left, plot_top + 2), "n/a", font=f, fill=(200, 200, 200, 255))

    tmp = f"{path}.{os.getpid()}.tmp"
    img.save(tmp, format="PNG")
    os.replace(tmp, path)
    return W, H


def genmon_graph_xml(cfg):
    g = graph_cfg()
    snap = query_snapshot(cfg)
    gpu = pick_gpu(snap, g)
    sample = None
    if gpu is not None:
        vp = vram_pct(gpu)
        sample = {
            "t": round(time.time(), 2),
            "util": gpu.util,
            "vram": None if vp is None else round(vp, 2),
            "temp": gpu.temp,
            "power": gpu.power,
        }
    hist = update_history(sample, g["graph_samples"])
    try:
        render_graph(hist, gpu, g)
        img_line = "<img>" + xml_escape(GRAPH_PATH) + "</img>"
    except Exception as exc:
        log(f"graph: {exc}")
        img_line = "<txt>" + xml_escape(panel_label(snap, cfg)) + "</txt>"
    tool_text = tooltip_text(snap, cfg)
    if snap.ok:
        proc = []
        for gg in snap.gpus:
            head = "Processes:" if len(snap.gpus) == 1 else f"GPU {gg.index} processes:"
            proc.append("\n".join([head] + ["  " + l for l in process_lines(gg, cfg)]))
        tool_text += "\n\n" + "\n".join(proc)
    tool = xml_escape(tool_text)
    click = xml_escape('xfce4-terminal --title="NVIDIA GPU Monitor" -x watch -n 1 nvidia-smi')
    return "\n".join([img_line, "<tool>" + tool + "</tool>",
                      "<txtclick>" + click + "</txtclick>",
                      "<iconclick>" + click + "</iconclick>"])



def main(argv=None):
    parser = argparse.ArgumentParser(prog=APP_ID, description=APP_NAME)
    parser.add_argument("--status", action="store_true", help="print GPU status and exit")
    parser.add_argument("--genmon", action="store_true",
                        help="print xfce4-genmon-plugin XML and exit")
    parser.add_argument("--genmon-graph", action="store_true",
                        help="print genmon XML with a scrolling GPU/VRAM histogram image and exit")
    parser.add_argument("--open-monitor", action="store_true",
                        help="open a terminal with nvtop or watch nvidia-smi")
    parser.add_argument("--version", action="version", version=f"{APP_ID} {VERSION}")
    args = parser.parse_args(argv)
    cfg = load_config()

    if args.status:
        snap = query_snapshot(cfg)
        print(status_text(snap, cfg))
        return 0 if snap.ok else 1
    if args.genmon:
        snap = query_snapshot(cfg)
        print(genmon_xml(snap, cfg))
        return 0
    if args.genmon_graph:
        print(genmon_graph_xml(cfg))
        return 0
    if args.open_monitor:
        return 0 if open_live_monitor(cfg) else 1

    if not os.path.exists(CONFIG_PATH):
        save_config(cfg)
    try:
        return run_indicator(cfg)
    except Exception:
        log("fatal error:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
