# nvidia-panel-monitor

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
nvidia-panel-monitor --genmon        # print xfce4-genmon-plugin XML
nvidia-panel-monitor --open-monitor  # open nvtop / watch nvidia-smi in a terminal
```

## Using it as a native Generic Monitor (genmon) item

If you prefer a native panel item, add **Generic Monitor** to the panel, set its command to:

```bash
~/.local/bin/nvidia-panel-monitor --genmon
```

and set the period to 2 seconds. `--genmon` prints `<txt>`, `<img>`, `<tool>` (tooltip with the full details) and `<txtclick>` / `<iconclick>` (opens the live monitor).

## Logs

The indicator appends startup, error, and quit messages to `/tmp/nvidia-panel-monitor.log`.

## License

MIT
