#!/usr/bin/env python3
"""
FaceDrop for Arch Linux + Hyprland.

Reuses the shared FaceDrop Windows core (relay client, LAN direct transfer,
Dynamic Notch, Summon File Dock, and Face Scan Approval) with Linux-native
paths and Hyprland desktop integration (notify-send, xdg-open).

Run:  python3 linux/facedrop_hypr.py
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN_DIR = os.path.join(ROOT, "windows")
if WIN_DIR not in sys.path:
    sys.path.insert(0, WIN_DIR)

# Point FaceDrop config & quarantine paths to XDG locations on Linux.
os.environ.setdefault("APPDATA", os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))
os.environ.setdefault("LOCALAPPDATA", os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))


def send_notification(title: str, body: str):
    """Show a native Wayland/Hyprland notification via notify-send if available."""
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-a", "FaceDrop", title, body])
        except Exception:
            pass


def main():
    try:
        import facedrop
    except ModuleNotFoundError as exc:
        if "tkinter" in str(exc):
            print(
                "[FaceDrop] tkinter is not installed.\n"
                "Install it on Arch Linux with:\n"
                "    sudo pacman -S tk\n",
                file=sys.stderr,
            )
            sys.exit(1)
        raise

    # Hook native Linux notifications into FaceDrop's log helper.
    orig_log = facedrop.FaceDropApp._log

    def linux_log(self, text):
        orig_log(self, text)
        if text.startswith("↓ Received "):
            send_notification("FaceDrop — Received", text[11:])
        elif text.startswith("✓ Sent "):
            send_notification("FaceDrop — Sent", text[7:])

    facedrop.FaceDropApp._log = linux_log
    facedrop.main()


if __name__ == "__main__":
    main()
