# FaceDrop for Arch Linux + Hyprland

This port runs FaceDrop natively on **Arch Linux + Hyprland** while keeping the `windows/` version unchanged.

## Quick Setup

```bash
chmod +x linux/run.sh linux/install_arch.sh
./linux/install_arch.sh
```

Or install manually:
```bash
sudo pacman -S --needed python tk libnotify
# Optional for camera Face ID recognition:
sudo pacman -S --needed python-opencv
```

## Run

```bash
./linux/run.sh
```

## Hyprland Integration

Copy the contents of `linux/hyprland.conf.snippet` into `~/.config/hypr/hyprland.conf` to pin the **Dynamic Notch** at the top-centre and float the **Face Scan Approval** window cleanly on top.

To autostart with Hyprland, uncomment the `exec-once` line in the snippet with your repo path.

## Paths on Linux
- **Config & Face ID data:** `~/.config/FaceDrop/`
- **Pending/quarantine folder:** `~/.local/share/FaceDrop/pending/`
- **Approved downloads:** `~/Downloads/FaceDrop/`
