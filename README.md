# nvidia-panel-monitor

Two ways to watch your NVIDIA GPU on XFCE:

1. **System tray indicator**: a color-coded graphics-card icon with a live label such as `6% 54°C 0.6G`, plus a click menu with full details.
2. **Panel histogram widget**: a Generic Monitor (`xfce4-genmon-plugin`) item that draws two live scrolling histograms, **GPU %** and **VRAM %**, styled like the other monitor widgets on the panel.

A live NVIDIA GPU monitor for the XFCE4 panel on Linux. It reads metrics from `nvidia-smi` and shows a small color-coded graphics-card icon with a live text label such as `6% 54°C 0.6G` (GPU utilization, temperature, VRAM used).

## Icon colors

| Icon | Meaning |
| --- | --- |
| Green | Below 60°C and below 60% GPU load |
| Amber | 60–79°C, or 60–89% GPU load |
| Red | 80°C or hotter, or 90%+ GPU load |
| Gray | `nvidia-smi` failed or no GPU was found |

With several GPUs, the icon shows the worst state of any GPU.

## Click menu

- GPU model name (one section per GPU on multi-GPU machines)
- GPU Utilization %, Memory Utilization %, VRAM Used / Total (GiB)
- Temperature (°C), Power Draw / Limit (W), Fan Speed (%)
- Active GPU processes (compute and graphics), with PID and VRAM, or `No active GPU processes`
- **Open Live Monitor**: opens `xfce4-terminal` running `nvtop` if installed, otherwise `watch -n 1 nvidia-smi`
- **Refresh Rate**: 1 s / 2 s / 5 s / 10 s (saved to the config)
- **Refresh Now**
- **Quit**

`nvidia-smi` runs in a background thread, so the panel and menu never freeze while it polls. Only one instance runs at a time.

## Requirements

- Python 3 with PyGObject and GTK 3 (`python3-gi`, `gir1.2-gtk-3.0`)
- AyatanaAppIndicator3 or AppIndicator3 (`gir1.2-ayatanaappindicator3-0.1`) for the panel label; without it the app falls back to a GTK status icon
- The NVIDIA driver (`nvidia-smi`)
- A panel with a **Notification Area / Status Tray** (or **Indicator Plugin**) item, which is where tray icons appear
- Optional: `xfce4-genmon-plugin`, `nvtop`, `xfce4-terminal`

No root is needed to install.

## Install

```bash
git clone https://github.com/jadamnoah/nvidia-panel-monitor.git
cd nvidia-panel-monitor
./install.sh
~/.local/bin/nvidia-panel-monitor &
```

`install.sh` installs, for the current user only:

| Path | What |
| --- | --- |
| `~/.local/bin/nvidia-panel-monitor` | launcher |
| `~/.local/share/nvidia-panel-monitor/` | `gpu_monitor.py`, `src/`, `icons/` (SVG + PNG) |
| `~/.local/share/icons/hicolor/scalable/apps/nvidia-panel-monitor-{green,yellow,red}.svg` | icons for the icon theme |
| `~/.local/share/applications/nvidia-panel-monitor.desktop` | application launcher |
| `~/.config/autostart/nvidia-panel-monitor.desktop` | starts the monitor when you log in |
| `~/.config/nvidia-panel-monitor/config.json` | config (created only if missing) |

## Configuration

`~/.config/nvidia-panel-monitor/config.json`:

```json
{
  "refresh_seconds": 2,
  "label_format": "{util}% {temp}°C {mem_used_gib}G",
  "multi_gpu_label": "all",
  "show_label": true,
  "warn_temp_c": 60,
  "crit_temp_c": 80,
  "warn_util_pct": 60,
  "crit_util_pct": 90,
  "max_processes": 8,
  "terminal": "",
  "nvidia_smi": "nvidia-smi"
}
```

- `label_format` placeholders: `{util}`, `{mem_util}`, `{temp}`, `{mem_used_gib}`, `{mem_total_gib}`, `{mem_used_mib}`, `{power}`, `{fan}`, `{index}`, `{name}`.
- `multi_gpu_label`: `all` (e.g. `G0 6% 54°C 0.6G | G1 95% 81°C 11.7G`), `primary` (GPU 0 only), or `summary` (max utilization and temperature, total VRAM).
- `show_label`: set to `false` to show only the icon.
- Send `SIGHUP` to reload the config without restarting.
- Restart the monitor after editing the config by hand.

## Command line

```bash
nvidia-panel-monitor                 # run the panel indicator
nvidia-panel-monitor --status        # print a summary to the terminal
nvidia-panel-monitor --genmon        # print xfce4-genmon-plugin XML (text label)
nvidia-panel-monitor --genmon-graph  # print genmon XML with the scrolling histogram image
nvidia-panel-monitor --open-monitor  # open nvtop / watch nvidia-smi in a terminal
```

## Panel histogram widget (Generic Monitor)

`nvidia-panel-monitor --genmon-graph` is meant to be run by the **Generic Monitor** panel plugin. On every tick it:

1. reads `nvidia-smi`,
2. appends the sample to a rolling history in `/tmp/nvidia-panel-monitor-history.json` (locked, written atomically),
3. draws `/tmp/nvidia-panel-monitor-graph.png` with Pillow, and
4. prints genmon XML: `<img>`, a `<tool>` tooltip with full stats and active GPU processes, and `<txtclick>` / `<iconclick>` that open `xfce4-terminal` running `watch -n 1 nvidia-smi`.

The image shows two side-by-side scrolling histograms: GPU utilization (orange, `#ff4f00`) and VRAM used in % (yellow, `#ffe500`), with the current values as small labels. The newest sample is at the right edge. Defaults match a 50 px dark panel: 122 x 42 px (about 56 px per histogram, 4 px gap), dark background `#1c1c1c`, subtle `#5a5a5a` frame, and a faint 50% guide line.

### Add it to a panel

1. Right-click the panel, choose **Panel > Add New Items...**, and add **Generic Monitor**.
2. Right-click the new item, choose **Properties**, and set:
   - **Command**: `/home/<you>/.local/bin/nvidia-panel-monitor --genmon-graph`
   - **Period**: `1.5` s (or `2` s)
   - **Label**: unchecked
3. Or configure it by hand. Find the plugin id, then create `~/.config/xfce4/panel/genmon-<id>.rc`:

```ini
Command=/home/adachan/.local/bin/nvidia-panel-monitor --genmon-graph
UpdatePeriod=1500
UseLabel=0
```

### Widget settings

Optional keys in `~/.config/nvidia-panel-monitor/config.json`:

| Key | Default | Meaning |
| --- | --- | --- |
| `graph_height` | `42` | image height in px (panel size 50 minus padding) |
| `graph_width` | `122` | total image width in px |
| `graph_box_width` | `0` | width of each histogram box in px; `0` derives it from `graph_width` |
| `graph_gap` | `4` | gap between the two histograms in px |
| `graph_samples` | `0` | samples (bars) per histogram; `0` fits one sample per bar-width px of the box |
| `graph_bar_width` | `1` | px per bar |
| `graph_background` | `#1c1c1c` | background color |
| `graph_border` | `#5a5a5a` | frame color |
| `graph_gpu_color` | `#ff4f00` | GPU % bars and label |
| `graph_vram_color` | `#ffe500` | VRAM % bars and label |
| `graph_labels` | `true` | draw the `GPU n%` / `VRAM n%` labels |
| `graph_font_size` | `9` | label font size in px (about 15% larger than the previous effective 8 px); each label shrinks only if it would not fit its box |
| `graph_gpu_index` | `0` | which GPU to graph on multi-GPU machines |

If Pillow is missing, the widget falls back to the compact text label.

## Using it as a native Generic Monitor (genmon) text item

If you prefer a native panel item, add **Generic Monitor** to the panel, set its command to:

```bash
~/.local/bin/nvidia-panel-monitor --genmon
```

and set the period to 2 seconds. `--genmon` prints `<txt>`, `<img>`, `<tool>` (tooltip with the full details) and `<txtclick>` / `<iconclick>` (opens the live monitor).

## Logs

The indicator appends startup, error, and quit messages to `/tmp/nvidia-panel-monitor.log`.

## License

MIT
