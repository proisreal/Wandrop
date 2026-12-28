#!/usr/bin/env python3
"""Install/remove FaceDrop autostart (Windows Startup folder shortcut).

Usage:
    python autostart.py            # install autostart
    python autostart.py --remove   # remove autostart

Prefers dist\\FaceDrop.exe if present, otherwise runs facedrop.py with pythonw.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STARTUP = os.path.join(
    os.environ.get("APPDATA", ""),
    r"Microsoft\Windows\Start Menu\Programs\Startup",
)
LINK = os.path.join(STARTUP, "FaceDrop.lnk")


def _target():
    exe = os.path.join(HERE, "dist", "FaceDrop.exe")
    if os.path.exists(exe):
        return exe, ""
    # fall back to pythonw + facedrop.py
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    return pyw, os.path.join(HERE, "facedrop.py")


def install():
    target, args = _target()
    os.makedirs(STARTUP, exist_ok=True)
    # Create a .lnk via PowerShell (no third-party deps).
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');"
        "$s.TargetPath='%s';$s.Arguments='%s';$s.WorkingDirectory='%s';"
        "$s.Description='FaceDrop file sharing';$s.Save()"
        % (LINK, target, args, HERE)
    )
    import subprocess
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    print(f"[FaceDrop] Autostart installed: {LINK}")
    print(f"            -> {target} {args}")


def remove():
    if os.path.exists(LINK):
        os.remove(LINK)
        print(f"[FaceDrop] Autostart removed: {LINK}")
    else:
        print("[FaceDrop] No autostart shortcut found.")


if __name__ == "__main__":
    if "--remove" in sys.argv:
        remove()
    else:
        install()
