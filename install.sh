#!/usr/bin/env bash
# Install nvidia-panel-monitor for the current user (no root needed).
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nvidia-panel-monitor"
ICON_DIR="${APP_DIR}/icons"
HICOLOR_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/nvidia-panel-monitor"

if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "Warning: nvidia-smi was not found in PATH; the monitor needs the NVIDIA driver." >&2
fi
if ! python3 -c "import PIL" >/dev/null 2>&1; then
  echo "Note: python3-pil (Pillow) is missing; the panel histogram widget will fall back to a text label." >&2
fi
if ! python3 -c "import gi; gi.require_version('Gtk', '3.0')" >/dev/null 2>&1; then
  echo "Warning: PyGObject with GTK 3 is missing (Ubuntu: sudo apt install python3-gi gir1.2-gtk-3.0)." >&2
fi

mkdir -p "$BIN_DIR" "$ICON_DIR" "$APP_DIR/src" "$HICOLOR_DIR" "$APPS_DIR" "$AUTOSTART_DIR" "$CONFIG_DIR"

install -m 755 "${SRC_DIR}/nvidia-panel-monitor" "${BIN_DIR}/nvidia-panel-monitor"
install -m 755 "${SRC_DIR}/gpu_monitor.py" "${APP_DIR}/gpu_monitor.py"
install -m 644 "${SRC_DIR}/gpu_monitor.py" "${APP_DIR}/src/gpu_monitor.py"
install -m 644 "${SRC_DIR}"/icons/*.svg "${ICON_DIR}/"
install -m 644 "${SRC_DIR}"/icons/*.png "${ICON_DIR}/"
for c in green yellow red; do
  install -m 644 "${SRC_DIR}/icons/nvidia-panel-monitor-${c}.svg" "${HICOLOR_DIR}/"
done

if [ ! -f "${CONFIG_DIR}/config.json" ]; then
  cat > "${CONFIG_DIR}/config.json" <<'JSON'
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
JSON
fi

desktop() {
  cat <<DESKTOP
[Desktop Entry]
Type=Application
Version=1.0
Name=NVIDIA GPU Monitor
Comment=Live NVIDIA GPU status in the XFCE panel
Exec=${BIN_DIR}/nvidia-panel-monitor
Icon=${ICON_DIR}/nvidia-panel-monitor-green.svg
Terminal=false
Categories=Utility;System;Monitor;
StartupNotify=false
X-GNOME-Autostart-enabled=true
DESKTOP
}

desktop > "${APPS_DIR}/nvidia-panel-monitor.desktop"
desktop > "${AUTOSTART_DIR}/nvidia-panel-monitor.desktop"
chmod 644 "${APPS_DIR}/nvidia-panel-monitor.desktop" "${AUTOSTART_DIR}/nvidia-panel-monitor.desktop"

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" >/dev/null 2>&1 || true

echo "Installed nvidia-panel-monitor:"
echo "  ${BIN_DIR}/nvidia-panel-monitor"
echo "  ${APP_DIR}/"
echo "  ${APPS_DIR}/nvidia-panel-monitor.desktop"
echo "  ${AUTOSTART_DIR}/nvidia-panel-monitor.desktop"
echo "  ${CONFIG_DIR}/config.json"
echo
echo "Start the tray indicator with:  ${BIN_DIR}/nvidia-panel-monitor &"
echo
echo "Panel histogram widget: add a Generic Monitor (genmon) item to a panel with"
echo "  Command: ${BIN_DIR}/nvidia-panel-monitor --genmon-graph"
echo "  Period:  1.5 s,  Label: off"
