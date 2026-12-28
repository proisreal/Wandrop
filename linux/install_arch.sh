#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "[FaceDrop] Installing Arch Linux dependencies (tk, libnotify)..."
sudo pacman -S --needed python tk libnotify

echo "[FaceDrop] Installing optional drag-and-drop (tkinterdnd2)..."
python3 -m pip install --user --break-system-packages tkinterdnd2 || \
  echo "[FaceDrop] Warning: tkinterdnd2 install skipped — file picker fallback will be used."

mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/facedrop.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=FaceDrop
Comment=AirDrop-style file sharing with Dynamic Notch and Face ID approval
Exec=$SCRIPT_DIR/run.sh
Icon=$SCRIPT_DIR/../assets/facedrop-icon.png
Terminal=false
Categories=Utility;Network;
EOF

echo "[FaceDrop] Done!"
echo "  Run now:       $SCRIPT_DIR/run.sh"
echo "  Hyprland rules: copy contents of $SCRIPT_DIR/hyprland.conf.snippet into ~/.config/hypr/hyprland.conf"
