#!/usr/bin/env python3
"""
FaceDrop for Windows — AirDrop-style file sharing via a relay server.

- Dark, minimal UI. Pair with relay URL + short code.
- Slim always-on-top drop bar pinned to bottom-centre. Drag files from
  Explorer onto it -> it expands -> release -> files send immediately.
- Closing the main window hides it to the drop bar (app keeps running,
  sending/receiving in the background). Right-click the bar: Open /
  Choose Files / Quit.
- Background receiver auto-saves to %USERPROFILE%\\Downloads\\FaceDrop.
- Folders are sent as .zip. Multiple files supported.
- Real Explorer drag-and-drop via tkinterdnd2 when installed, with a
  file-picker fallback (see run.bat / build_exe.bat).

Stdlib only, except optional tkinterdnd2.
"""
import hashlib
import json
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import urllib.error
import zipfile
from tkinter import filedialog, messagebox, ttk

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except Exception:
    TkinterDnD = None
    DND_FILES = None
    HAS_DND = False

try:
    from src.face_engine import (
        ENROLL_CAPTURES,
        ENROLL_PROMPTS,
        FaceEngine,
        FaceStore,
        HAS_CV2,
        PendingManager,
        UnlockScanner,
    )
except Exception:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from src.face_engine import (
        ENROLL_CAPTURES,
        ENROLL_PROMPTS,
        FaceEngine,
        FaceStore,
        HAS_CV2,
        PendingManager,
        UnlockScanner,
    )

APP_NAME = "FaceDrop"
VERSION = "1.1.0"

# ---- palette (exact Windows-FaceID theme) ----
BG = "#0b0f17"
PANEL = "#121826"
PANEL2 = "#171f31"
BORDER = "#243044"
TEXT = "#f8fafc"
MUTED = "#8b95a9"
ACCENT = "#3b82f6"       # blue
ACCENT_DARK = "#1d4ed8"
AMBER = "#f59e0b"
DANGER = "#ef4444"
OK = "#22c55e"

CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DEFAULT_SAVE_DIR = os.path.join(os.path.expanduser("~"), "Downloads", APP_NAME)


# ============================ core (no GUI) ============================
def sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def zip_folder(folder, out_path):
    """Zip a folder (contents at archive root) to out_path. Returns out_path."""
    folder = os.path.abspath(folder)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _dirs, files in os.walk(folder):
            for name in files:
                full = os.path.join(root, name)
                z.write(full, os.path.relpath(full, folder))
    return out_path


def prepare_send_items(paths):
    """Turn user-picked paths into a list of files to upload.

    Files pass through; folders become a temp .zip named <folder>.zip.
    Returns list of (file_path, display_name).
    """
    items = []
    tmpdir = tempfile.mkdtemp(prefix="facedrop_")
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        if os.path.isdir(p):
            name = os.path.basename(os.path.abspath(p)) or "folder"
            out = os.path.join(tmpdir, name + ".zip")
            zip_folder(p, out)
            items.append((out, name + ".zip"))
        else:
            items.append((p, os.path.basename(p)))
    return items


def parse_dnd_files(data):
    """Parse tkinterdnd2 DND_FILES payload: '{C:/a b.txt} {C:/c.txt}'."""
    files, cur, in_brace = [], "", False
    for ch in data.strip():
        if ch == "{":
            in_brace = True
        elif ch == "}":
            in_brace = False
        elif ch == " " and not in_brace:
            if cur:
                files.append(cur)
                cur = ""
        else:
            cur += ch
    if cur:
        files.append(cur)
    return files


class Config:
    def __init__(self):
        self.relay_url = ""
        self.code = ""
        self.device_name = socket.gethostname() or "PC"
        self.device_id = ""
        self.token = ""
        self.save_dir = DEFAULT_SAVE_DIR
        self.load()

    def load(self):
        try:
            with open(CONFIG_PATH) as f:
                d = json.load(f)
            for k in ("relay_url", "code", "device_name", "device_id", "token", "save_dir"):
                if k in d and d[k]:
                    setattr(self, k, d[k])
        except Exception:
            pass

    def save(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_PATH, "w") as f:
                json.dump({"relay_url": self.relay_url, "code": self.code,
                           "device_name": self.device_name, "device_id": self.device_id,
                           "token": self.token, "save_dir": self.save_dir}, f, indent=2)
        except Exception:
            pass

    @property
    def paired(self):
        return bool(self.relay_url and self.code and self.device_id)


class ApiClient:
    """Talks to the FaceDrop relay using only urllib (stdlib)."""

    def __init__(self, base_url):
        self.base = (base_url or "").rstrip("/")

    def _url(self, path):
        return self.base + path

    def _post_json(self, path, payload):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self._url(path), data=data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")

    def _get_json(self, path):
        with urllib.request.urlopen(self._url(path), timeout=30) as r:
            return json.loads(r.read().decode() or "{}")

    def register(self, code, name, platform="windows", lan_url=""):
        return self._post_json("/register", {"code": code, "name": name,
                                             "platform": platform, "lan_url": lan_url})

    @staticmethod
    def try_direct_upload(lan_url, file_path, display_name=None):
        """Try direct same-Wi-Fi upload to peer's lan_url. Returns True on success."""
        if not lan_url:
            return False
        base = lan_url.rstrip("/")
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=1.5) as r:
                if r.status != 200:
                    return False
            name = display_name or os.path.basename(file_path)
            size = os.path.getsize(file_path)
            req = urllib.request.Request(
                f"{base}/direct_upload",
                data=open(file_path, "rb"),
                method="POST",
                headers={
                    "Content-Length": str(size),
                    "Content-Type": "application/octet-stream",
                    "X-Filename": name,
                },
            )
            with urllib.request.urlopen(req, timeout=600) as r:
                return 200 <= r.status < 300
        except Exception:
            return False

    def devices(self, code, device_id):
        from urllib.parse import quote
        return self._get_json(f"/devices?code={quote(code)}&device_id={quote(device_id)}")

    def create_transfer(self, code, from_device, to_device, filename, size, sha256, content_type=""):
        return self._post_json("/transfers", {"code": code, "from_device": from_device,
                                              "to_device": to_device, "filename": filename,
                                              "size": size, "sha256": sha256,
                                              "content_type": content_type})

    def upload(self, transfer_id, file_path):
        size = os.path.getsize(file_path)
        req = urllib.request.Request(self._url(f"/transfers/{transfer_id}/upload"),
                                     data=open(file_path, "rb"), method="POST",
                                     headers={"Content-Length": str(size),
                                              "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read().decode() or "{}")

    def inbox(self, code, device_id):
        from urllib.parse import quote
        return self._get_json(f"/inbox?code={quote(code)}&device_id={quote(device_id)}")

    def download(self, transfer_id, code, device_id, dest_path):
        from urllib.parse import quote
        url = self._url(f"/transfers/{transfer_id}/download?code={quote(code)}&device_id={quote(device_id)}")
        with urllib.request.urlopen(url, timeout=600) as r:
            with open(dest_path, "wb") as f:
                shutil.copyfileobj(r, f, 65536)

    def ack(self, transfer_id, code, device_id):
        return self._post_json(f"/transfers/{transfer_id}/ack", {"code": code, "device_id": device_id})

    def send_decision(self, transfer_id, code, device_id, decision, approver_name=""):
        return self._post_json(f"/transfers/{transfer_id}/decision", {
            "code": code,
            "device_id": device_id,
            "decision": decision,
            "approver_name": approver_name,
        })

    def send_file(self, code, from_device, to_device, file_path, display_name=None):
        name = display_name or os.path.basename(file_path)
        sha = sha256_of_file(file_path)
        t = self.create_transfer(code, from_device, to_device, name,
                                 os.path.getsize(file_path), sha)
        self.upload(t["id"], file_path)
        return t["id"]


# ============================ GUI ============================
class FaceDropApp:
    def __init__(self, root):
        self.root = root
        self.cfg = Config()
        self.client = ApiClient(self.cfg.relay_url)
        self.face_store = FaceStore()
        self.face_engine = FaceEngine(self.face_store)
        self.pending_mgr = PendingManager(save_dir=self.cfg.save_dir)
        self.pending_queue = []    # list of transfer dicts awaiting face approval
        self._active_approval = None
        self.ui_queue = queue.Queue()
        self.devices = []          # list of device dicts
        self.target = "all"        # "all" or device_id
        self.recent_files = []     # list of (direction, name)
        self._dock_mode = False    # True when enlarged into scrollable File Dock
        self._hide_after_id = None
        self._wave_phase = 0
        self._wave_active = False
        self._stop = False
        self._build_main_window()
        self._build_drop_bar()
        self._refresh_pairing_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.hide_main)
        self.root.bind("<Button-3>", self._bar_menu_popup)
        self.root.after(150, self._drain_queue)
        if self.cfg.paired:
            self._start_background()
            self._set_status(f"Paired as {self.cfg.device_name} — receiving in background.")
        else:
            self._set_status("Enter relay URL + pairing code, then Connect.")

    # ---------- main window ----------
    def _build_main_window(self):
        self.root.title(f"{APP_NAME} {VERSION}")
        self.root.geometry("520x560")
        self.root.configure(bg=BG)
        self.root.minsize(460, 480)
        icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets", "facedrop-icon.png",
        )
        if os.path.exists(icon_path):
            try:
                self._app_icon = tk.PhotoImage(file=icon_path)
                self.root.iconphoto(True, self._app_icon)
            except Exception:
                pass

        pad = {"padx": 16, "pady": 8}
        frame = tk.Frame(self.root, bg=BG)
        frame.pack(fill="both", expand=True, **pad)

        tk.Label(frame, text="FaceDrop", bg=BG, fg=TEXT,
                 font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(frame, text="Send files to your phone / PC — even on different WiFis.",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 12))

        # Pairing card
        card = tk.Frame(frame, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", pady=(0, 12))
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(fill="x", padx=12, pady=10)

        def entry_row(label, var, width=44, show=None):
            tk.Label(inner, text=label, bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w")
            e = tk.Entry(inner, textvariable=var, bg=PANEL2, fg=TEXT, insertbackground=TEXT,
                         relief="flat", highlightbackground=BORDER, highlightthickness=1,
                         font=("Segoe UI", 10), width=width, show=show or "")
            e.pack(fill="x", pady=(2, 8))
            return e

        self.var_relay = tk.StringVar(value=self.cfg.relay_url)
        self.var_code = tk.StringVar(value=self.cfg.code)
        self.var_name = tk.StringVar(value=self.cfg.device_name)
        entry_row("Relay URL  (e.g. https://your-relay.onrender.com)", self.var_relay)
        entry_row("Pairing code  (same code on every device in the room)", self.var_code)
        entry_row("This device's name", self.var_name)

        btn_row = tk.Frame(inner, bg=PANEL)
        btn_row.pack(fill="x")
        self.btn_connect = tk.Button(btn_row, text="Connect", bg=ACCENT, fg="#06231f",
                                     activebackground=ACCENT, relief="flat",
                                     font=("Segoe UI", 10, "bold"), padx=18, pady=4,
                                     command=self.on_connect)
        self.btn_connect.pack(side="left")
        self.btn_unpair = tk.Button(btn_row, text="Unpair", bg=PANEL2, fg=MUTED,
                                    activebackground=PANEL2, relief="flat",
                                    font=("Segoe UI", 9), padx=12, pady=4,
                                    command=self.on_unpair)
        self.btn_unpair.pack(side="left", padx=(8, 0))
        self.lbl_pair_state = tk.Label(btn_row, text="", bg=PANEL, fg=OK, font=("Segoe UI", 9))
        self.lbl_pair_state.pack(side="left", padx=(10, 0))

        # Devices card
        card2 = tk.Frame(frame, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card2.pack(fill="x", pady=(0, 12))
        inner2 = tk.Frame(card2, bg=PANEL)
        inner2.pack(fill="x", padx=12, pady=10)
        tk.Label(inner2, text="Send to", bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        self.var_target = tk.StringVar(value="all")
        self.target_frame = tk.Frame(inner2, bg=PANEL)
        self.target_frame.pack(fill="x", pady=(4, 2))
        self.lbl_devices_empty = tk.Label(inner2, text="No other devices yet — pair another device with the same code.",
                                          bg=PANEL, fg=MUTED, font=("Segoe UI", 9), wraplength=440, justify="left")
        self.lbl_devices_empty.pack(anchor="w")

        # Send card
        card3 = tk.Frame(frame, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card3.pack(fill="x", pady=(0, 12))
        inner3 = tk.Frame(card3, bg=PANEL)
        inner3.pack(fill="x", padx=12, pady=10)
        tk.Label(inner3, text="Send files / folders (folders go as .zip)", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 9)).pack(anchor="w")
        row = tk.Frame(inner3, bg=PANEL)
        row.pack(fill="x", pady=(6, 4))
        tk.Button(row, text="Choose Files…", bg=PANEL2, fg=TEXT, activebackground=PANEL2,
                  relief="flat", font=("Segoe UI", 10), padx=14, pady=5,
                  command=self.on_choose_files).pack(side="left")
        tk.Button(row, text="Choose Folder…", bg=PANEL2, fg=TEXT, activebackground=PANEL2,
                  relief="flat", font=("Segoe UI", 10), padx=14, pady=5,
                  command=self.on_choose_folder).pack(side="left", padx=(8, 0))
        self.progress = ttk.Style()
        self.progress.theme_use("clam")
        self.progress.configure("green.Horizontal.TProgressbar", background=ACCENT, troughcolor=PANEL2)
        self.bar = ttk.Progressbar(inner3, style="green.Horizontal.TProgressbar", mode="determinate")
        self.bar.pack(fill="x", pady=(8, 2))
        self.lbl_progress = tk.Label(inner3, text="", bg=PANEL, fg=MUTED, font=("Segoe UI", 9))
        self.lbl_progress.pack(anchor="w")

        # Save dir + log
        tk.Label(frame, text=f"Incoming files save to:  {self.cfg.save_dir}", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 6))
        self.log = tk.Text(frame, bg=PANEL, fg=TEXT, relief="flat", height=7,
                           font=("Consolas", 8), highlightbackground=BORDER, highlightthickness=1)
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

        self.lbl_status = tk.Label(frame, text="", bg=BG, fg=ACCENT, font=("Segoe UI", 9))
        self.lbl_status.pack(anchor="w", pady=(8, 0))

        if not HAS_DND:
            tk.Label(frame, text="Note: tkinterdnd2 not installed — use Choose Files, or run run.bat to enable Explorer drag-and-drop.",
                     bg=BG, fg=MUTED, font=("Segoe UI", 8), wraplength=480).pack(anchor="w", pady=(6, 0))

    # ---------- drop bar ----------
    def _build_drop_bar(self):
        self.bar_window = tk.Toplevel(self.root)
        self.bar_window.title(APP_NAME)
        self.bar_window.overrideredirect(True)
        self.bar_window.attributes("-topmost", True)
        try:
            self.bar_window.attributes("-transparentcolor", "black")
        except Exception:
            pass
        self.bar_window.configure(bg=BG)
        self.bar_frame = tk.Frame(self.bar_window, bg=PANEL, highlightbackground=ACCENT,
                                  highlightthickness=1)
        self.bar_frame.pack(fill="both", expand=True)
        self.bar_label = tk.Label(self.bar_frame, text=f"  {APP_NAME} — drop files here to send  ",
                                  bg=PANEL, fg=TEXT, font=("Segoe UI", 9, "bold"))
        self.bar_label.pack(side="left", padx=10, pady=8)
        self.bar_hint = tk.Label(self.bar_frame, text="right-click for menu", bg=PANEL, fg=MUTED,
                                 font=("Segoe UI", 8))
        self.bar_hint.pack(side="right", padx=10)

        # context menu
        self.bar_menu = tk.Menu(self.bar_window, tearoff=0, bg=PANEL, fg=TEXT,
                                activebackground=PANEL2, activeforeground=TEXT)
        self.bar_menu.add_command(label="Open", command=self.show_main)
        self.bar_menu.add_command(label="Summon File Dock", command=self.summon_file_dock)
        self.bar_menu.add_command(label="Choose Files…", command=self.on_choose_files)
        self.bar_menu.add_separator()
        self.bar_menu.add_command(label="Quit", command=self.quit_app)
        for w in (self.bar_frame, self.bar_label, self.bar_hint):
            w.bind("<Button-3>", self._bar_menu_popup)
            w.bind("<Double-Button-1>", lambda e: self.show_main())
        self.bar_window.bind("<Button-3>", self._bar_menu_popup)

        # Scrollable File Dock container (hidden until "Summon File Dock" is clicked)
        self.dock_container = tk.Frame(self.bar_frame, bg=PANEL)
        dock_hdr = tk.Frame(self.dock_container, bg=PANEL)
        dock_hdr.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(dock_hdr, text="FILE DOCK  (recent transfers)", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Button(dock_hdr, text="Hide", bg=PANEL2, fg=TEXT, relief="flat",
                  font=("Segoe UI", 8), padx=8, pady=2,
                  command=self.hide_file_dock).pack(side="right")
        list_wrap = tk.Frame(self.dock_container, bg=PANEL)
        list_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.dock_scroll = tk.Scrollbar(list_wrap, orient="vertical")
        self.dock_listbox = tk.Listbox(
            list_wrap, bg=PANEL2, fg=TEXT, relief="flat",
            highlightbackground=BORDER, highlightthickness=1,
            selectbackground=ACCENT_DARK, selectforeground=TEXT,
            font=("Segoe UI", 9), yscrollcommand=self.dock_scroll.set,
        )
        self.dock_scroll.config(command=self.dock_listbox.yview)
        self.dock_listbox.pack(side="left", fill="both", expand=True)
        self.dock_scroll.pack(side="right", fill="y")

        if HAS_DND:
            try:
                for w in (self.bar_frame, self.bar_label, self.bar_hint, self.dock_listbox):
                    w.drop_target_register(DND_FILES)
                    w.dnd_bind("<<DropEnter>>", self._on_drag_enter)
                    w.dnd_bind("<<DropLeave>>", self._on_drag_leave)
                    w.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:
                pass

        # Pill is hidden by default when idle; shown only during transfer or when summoned.
        self._position_bar(False)
        self.bar_window.withdraw()

    def _position_bar(self, expanded=False):
        """Top-centre flush Dynamic Notch (pure #000000, y=0, ~240px expanding to ~330px)."""
        try:
            sw = self.bar_window.winfo_screenwidth()
            if self._dock_mode:
                w, h = 480, 260
            elif expanded:
                w, h = 330, 88
            else:
                w, h = 240, 46
            x = (sw - w) // 2
            y = 0
            self.bar_window.geometry(f"{w}x{h}+{x}+{y}")
            self.bar_frame.configure(bg="#000000", highlightbackground=ACCENT)
            self.bar_label.configure(bg="#000000")
            self.bar_hint.configure(bg="#000000")
        except Exception:
            pass

    def _on_drag_enter(self, _event=None):
        """Show the top-centre notch only when the user is dragging/holding a file."""
        if not self._dock_mode:
            self.bar_window.deiconify()
            self.bar_window.lift()
        self._bar_expand(True)

    def _on_drag_leave(self, _event=None):
        """Hide the notch again when the dragged file leaves."""
        self._bar_expand(False)
        if not self._dock_mode:
            self.bar_window.withdraw()

    def _bar_expand(self, expanded):
        self._wave_active = bool(expanded)
        self.bar_label.configure(
            text="  Release to send  " if expanded else f"  {APP_NAME} — drop to send  ",
            fg=ACCENT if expanded else TEXT)
        self._position_bar(expanded)
        if expanded:
            self._animate_waves()
        elif hasattr(self, "wave_canvas"):
            try:
                self.wave_canvas.delete("all")
                self.wave_canvas.pack_forget()
            except Exception:
                pass

    def _animate_waves(self):
        """Short outward wave rings flowing just past the edge of the top notch."""
        if not self._wave_active or self._stop:
            return
        try:
            if not hasattr(self, "wave_canvas"):
                self.wave_canvas = tk.Canvas(
                    self.bar_frame, height=18, bg="#000000", highlightthickness=0
                )
            c = self.wave_canvas
            if not c.winfo_ismapped():
                c.pack(side="bottom", fill="x")
            c.delete("all")
            cx, cy = (c.winfo_width() or 320) // 2, 9
            for i in range(2):
                r = ((self._wave_phase + i * 16) % 28) + 6
                color = ACCENT if r < 20 else "#1e3a5f"
                c.create_oval(cx - r, cy - r * 0.18, cx + r, cy + r * 0.18,
                              outline=color, width=1.2)
            self._wave_phase = (self._wave_phase + 3) % 28
            self.bar_window.after(60, self._animate_waves)
        except Exception:
            pass

    def _show_pill_transfer(self, text, auto_hide_ms=None):
        if self._hide_after_id:
            try:
                self.bar_window.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None
        self.bar_label.configure(text=f"  {text}  ", fg=ACCENT)
        if not self._dock_mode:
            self._position_bar(False)
        self.bar_window.deiconify()
        self.bar_window.lift()
        if auto_hide_ms and not self._dock_mode:
            self._hide_after_id = self.bar_window.after(auto_hide_ms, self.bar_window.withdraw)

    def summon_file_dock(self):
        """Show the pill and enlarge it into a scrollable File Dock."""
        self._dock_mode = True
        self._refresh_dock_list()
        self.bar_label.pack_forget()
        self.bar_hint.pack_forget()
        self.dock_container.pack(fill="both", expand=True)
        self._position_bar(False)
        self.bar_window.deiconify()
        self.bar_window.lift()

    def hide_file_dock(self):
        """Collapse and hide the File Dock back to idle."""
        self._dock_mode = False
        self.dock_container.pack_forget()
        self.bar_label.pack(side="left", padx=10, pady=8)
        self.bar_hint.pack(side="right", padx=10)
        self._position_bar(False)
        self.bar_window.withdraw()

    def _refresh_dock_list(self):
        try:
            self.dock_listbox.delete(0, "end")
            if not self.recent_files:
                self.dock_listbox.insert("end", "No transfers yet.")
            else:
                for direction, name in self.recent_files:
                    self.dock_listbox.insert("end", f"{direction}  {name}")
        except Exception:
            pass

    def _bar_expand(self, expanded):
        self.bar_label.configure(
            text="  Release to send!  " if expanded else f"  {APP_NAME} — drop files here to send  ",
            fg=ACCENT if expanded else TEXT)
        self._position_bar(expanded)

    def _bar_menu_popup(self, event):
        try:
            self.bar_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.bar_menu.grab_release()

    def _on_drop(self, event):
        self._bar_expand(False)
        paths = parse_dnd_files(event.data)
        if paths:
            self.send_paths(paths)

    # ---------- window behaviour ----------
    def hide_main(self):
        """Close button -> hide main window, keep drop bar + background IO."""
        self.root.withdraw()
        self.bar_window.deiconify()
        self.bar_window.lift()

    def show_main(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def quit_app(self):
        self._stop = True
        try:
            self.bar_window.destroy()
        except Exception:
            pass
        self.root.destroy()

    # ---------- pairing ----------
    def _refresh_pairing_ui(self):
        if self.cfg.paired:
            self.lbl_pair_state.configure(text=f"● Paired ({self.cfg.code})", fg=OK)
        else:
            self.lbl_pair_state.configure(text="○ Not paired", fg=MUTED)

    def on_connect(self):
        relay = self.var_relay.get().strip()
        code = self.var_code.get().strip().upper()
        name = self.var_name.get().strip() or "PC"
        if not relay or not code:
            messagebox.showwarning(APP_NAME, "Enter both the relay URL and the pairing code.")
            return
        if not relay.startswith("http"):
            relay = "http://" + relay
        self.cfg.relay_url, self.cfg.code, self.cfg.device_name = relay, code, name
        self.client = ApiClient(relay)
        self._set_status("Connecting…")
        threading.Thread(target=self._connect_worker, daemon=True).start()

    def _connect_worker(self):
        try:
            lan_url = self._local_lan_url()
            r = self.client.register(self.cfg.code, self.cfg.device_name, lan_url=lan_url)
            self.cfg.device_id = r["device_id"]
            self.cfg.token = r.get("token", "")
            self.cfg.save()
            self.ui_queue.put(("paired", "Connected."))
        except Exception as e:
            self.ui_queue.put(("error", f"Could not reach relay: {e}"))

    def _local_lan_url(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return f"http://{ip}:8766"
        except Exception:
            return ""

    def on_unpair(self):
        self.cfg.device_id = ""
        self.cfg.token = ""
        self.cfg.save()
        self._refresh_pairing_ui()
        self._set_status("Unpaired. Background receiving stopped.")
        self._render_devices([])

    # ---------- sending ----------
    def on_choose_files(self):
        if not self.cfg.paired:
            messagebox.showwarning(APP_NAME, "Pair first (relay URL + code).")
            return
        paths = filedialog.askopenfilenames(title="Choose files to send")
        if paths:
            self.send_paths(list(paths))

    def on_choose_folder(self):
        if not self.cfg.paired:
            messagebox.showwarning(APP_NAME, "Pair first (relay URL + code).")
            return
        p = filedialog.askdirectory(title="Choose a folder to send (as .zip)")
        if p:
            self.send_paths([p])

    def send_paths(self, paths):
        if not self.cfg.paired:
            self._log("Not paired — pair first.")
            return
        items = prepare_send_items(paths)
        if not items:
            return
        target = self.var_target.get() if hasattr(self, "var_target") else "all"
        threading.Thread(target=self._send_worker, args=(items, target), daemon=True).start()

    def _send_worker(self, items, target):
        total = len(items)
        peer_lan = ""
        if target != "all":
            for d in self.devices:
                if d.get("device_id") == target:
                    peer_lan = d.get("lan_url", "")
                    break
        for i, (path, name) in enumerate(items, 1):
            try:
                self.ui_queue.put(("progress", (i - 1) / total, f"Sending {name}…"))
                if peer_lan and self.client.try_direct_upload(peer_lan, path, name):
                    self.ui_queue.put(("log", f"✓ Sent {name} (direct Wi-Fi)"))
                else:
                    self.client.send_file(self.cfg.code, self.cfg.device_id, target, path, name)
                    self.ui_queue.put(("log", f"✓ Sent {name}"))
            except Exception as e:
                self.ui_queue.put(("log", f"✗ Failed {name}: {e}"))
        self.ui_queue.put(("progress", 1.0, "Done."))

    # ---------- background: devices + receiver ----------
    def _start_background(self):
        if getattr(self, "_bg_started", False):
            return
        self._bg_started = True
        threading.Thread(target=self._devices_loop, daemon=True).start()
        threading.Thread(target=self._receiver_loop, daemon=True).start()
        threading.Thread(target=self._lan_receiver_loop, daemon=True).start()

    def _lan_receiver_loop(self):
        """Lightweight direct same-Wi-Fi receiver on port 8766."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        app = self

        class LanHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path.rstrip("/") == "/health":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok":true}')
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if self.path.rstrip("/") != "/direct_upload":
                    self.send_response(404)
                    self.end_headers()
                    return
                fname = os.path.basename(self.headers.get("X-Filename") or "file")
                length = int(self.headers.get("Content-Length") or 0)
                os.makedirs(app.cfg.save_dir, exist_ok=True)
                dest = os.path.join(app.cfg.save_dir, fname)
                base, ext = os.path.splitext(dest)
                n = 1
                while os.path.exists(dest):
                    dest = f"{base} ({n}){ext}"
                    n += 1
                app.ui_queue.put(("progress", 0.3, f"Receiving {fname} (Wi-Fi)…"))
                with open(dest, "wb") as f:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        f.write(chunk)
                        remaining -= len(chunk)
                app.ui_queue.put(("log", f"↓ Received {fname} (direct Wi-Fi)"))
                app.ui_queue.put(("progress", 1.0, f"Received {fname}"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        try:
            srv = ThreadingHTTPServer(("0.0.0.0", 8766), LanHandler)
            srv.serve_forever()
        except Exception:
            pass

    def _devices_loop(self):
        while not self._stop:
            if self.cfg.paired:
                try:
                    devs = self.client.devices(self.cfg.code, self.cfg.device_id)
                    self.ui_queue.put(("devices", devs))
                except Exception:
                    pass
            time.sleep(5)

    def _receiver_loop(self):
        while not self._stop:
            if self.cfg.paired:
                try:
                    for t in self.client.inbox(self.cfg.code, self.cfg.device_id):
                        self._receive_one(t)
                except Exception:
                    pass
            time.sleep(3)

    def _receive_one(self, t):
        if self.face_store.require_face_approval:
            # Stage in quarantine; do NOT save to Downloads\FaceDrop or ack yet.
            staged = self.pending_mgr.stage_path(t["id"], t["filename"])
            self.ui_queue.put(("progress", 0.3, f"Incoming {t['filename']} — awaiting face approval"))
            self.client.download(t["id"], self.cfg.code, self.cfg.device_id, staged)
            got = sha256_of_file(staged)
            if t.get("sha256") and got != t["sha256"]:
                self.ui_queue.put(("log", f"✗ {t['filename']}: checksum mismatch (quarantined)"))
            self.ui_queue.put(("pending_approval", t))
            return

        # Auto-save mode (when "Require face scan" toggle is OFF)
        os.makedirs(self.cfg.save_dir, exist_ok=True)
        self.ui_queue.put(("progress", 0.3, f"Receiving {t['filename']}…"))
        dest = os.path.join(self.cfg.save_dir, t["filename"])
        # avoid overwriting
        base, ext = os.path.splitext(dest)
        n = 1
        while os.path.exists(dest):
            dest = f"{base} ({n}){ext}"
            n += 1
        self.client.download(t["id"], self.cfg.code, self.cfg.device_id, dest)
        got = sha256_of_file(dest)
        if t.get("sha256") and got != t["sha256"]:
            self.ui_queue.put(("log", f"✗ {t['filename']}: checksum mismatch, kept anyway"))
        else:
            self.ui_queue.put(("log", f"↓ Received {t['filename']}"))
        self.ui_queue.put(("progress", 1.0, f"Received {t['filename']}"))
        self.client.ack(t["id"], self.cfg.code, self.cfg.device_id)

    # ---------- UI queue ----------
    def _drain_queue(self):
        try:
            while True:
                msg = self.ui_queue.get_nowait()
                kind = msg[0]
                if kind == "paired":
                    self._refresh_pairing_ui()
                    self._set_status("Connected — receiving in background.")
                    self._log("Paired. You can close this window; the drop bar stays.")
                    self._start_background()
                elif kind == "error":
                    self._set_status(msg[1])
                    self._log(msg[1])
                elif kind == "devices":
                    self._render_devices(msg[1])
                elif kind == "progress":
                    frac, text = msg[1], msg[2]
                    self.bar["value"] = frac * 100
                    self.lbl_progress.configure(text=text)
                    if frac >= 1.0:
                        self._show_pill_transfer(text, auto_hide_ms=2000)
                    else:
                        self._show_pill_transfer(text)
                elif kind == "log":
                    self._log(msg[1])
                    if msg[1].startswith("✓ Sent "):
                        self.recent_files.insert(0, ("↑ Sent", msg[1][7:]))
                        self._refresh_dock_list()
                    elif msg[1].startswith("↓ Received "):
                        self.recent_files.insert(0, ("↓ Received", msg[1][11:]))
                        self._refresh_dock_list()
                elif kind == "pending_approval":
                    self.pending_queue.append(msg[1])
                    self._show_pill_transfer(f"📩 {msg[1]['filename']} — look at camera")
                    if self._active_approval is None:
                        self._process_next_approval()
        except queue.Empty:
            pass
        self.root.after(150, self._drain_queue)

    def _render_devices(self, devs):
        self.devices = devs
        for w in self.target_frame.winfo_children():
            w.destroy()
        others = [d for d in devs if d["device_id"] != self.cfg.device_id]
        self.lbl_devices_empty.pack_forget()
        tk.Radiobutton(self.target_frame, text="Everyone in the room (broadcast)",
                       variable=self.var_target, value="all", bg=PANEL, fg=TEXT,
                       activebackground=PANEL, selectcolor=PANEL,
                       font=("Segoe UI", 10)).pack(anchor="w")
        for d in others:
            dot = "●" if d.get("online") else "○"
            label = f"{dot} {d['name']}  ({d['platform']})"
            tk.Radiobutton(self.target_frame, text=label, variable=self.var_target,
                           value=d["device_id"], bg=PANEL, fg=TEXT,
                           activebackground=PANEL, selectcolor=PANEL,
                           font=("Segoe UI", 10)).pack(anchor="w")
        if not others:
            self.lbl_devices_empty.pack(anchor="w")

    def _set_status(self, text):
        try:
            self.lbl_status.configure(text=text)
        except Exception:
            pass

    def _log(self, text):
        try:
            self.log.configure(state="normal")
            self.log.insert("end", text + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        except Exception:
            pass


    # ---------- Face ID approval queue ----------
    def _process_next_approval(self):
        if not self.pending_queue:
            self._active_approval = None
            return
        t = self.pending_queue[0]
        self._active_approval = t
        win = tk.Toplevel(self.root)
        win.title("FaceDrop — Face Scan Approval")
        win.configure(bg=BG)
        win.geometry("420x500")
        win.attributes("-topmost", True)

        idx_label = f"File 1 of {len(self.pending_queue)}"
        tk.Label(win, text=idx_label, bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(pady=(12, 0))
        tk.Label(win, text=t["filename"], bg=BG, fg=TEXT, font=("Segoe UI", 13, "bold")).pack(pady=(2, 2))
        size_kb = max(1, int(t.get("size") or 0) // 1024)
        tk.Label(win, text=f"{size_kb} KB  ·  from {t.get('from_device', 'sender')[:8]}",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(pady=(0, 10))

        # Camera oval guide + sweeping blue scan line
        canvas = tk.Canvas(win, width=300, height=210, bg=PANEL, highlightthickness=1,
                           highlightbackground=BORDER)
        canvas.pack(pady=4)
        canvas.create_oval(90, 22, 210, 188, outline="#ffffff", width=2)
        scan_line = canvas.create_line(92, 40, 208, 40, fill=ACCENT, width=2)

        lbl_state = tk.Label(win, text="Look at camera to verify your face…",
                             bg=BG, fg=AMBER, font=("Segoe UI", 10, "bold"))
        lbl_state.pack(pady=(8, 4))

        prog = ttk.Progressbar(win, mode="determinate", maximum=100, length=300)
        prog.pack(pady=(0, 8))

        # Password fallback
        pw_frame = tk.Frame(win, bg=BG)
        pw_frame.pack(pady=(2, 8))
        tk.Label(pw_frame, text="Password fallback:", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        pw_var = tk.StringVar()
        pw_entry = tk.Entry(pw_frame, textvariable=pw_var, show="•", bg=PANEL2, fg=TEXT,
                            insertbackground=TEXT, relief="flat", width=16)
        pw_entry.pack(side="left", padx=(6, 0))

        btn_row = tk.Frame(win, bg=BG)
        btn_row.pack(pady=10)
        state = {"verified": False, "approver": "", "closed": False, "scan_y": 40, "scan_dir": 4}

        def do_accept(_e=None):
            if not state["verified"] or state["closed"]:
                return
            state["closed"] = True
            self.pending_queue.pop(0)
            self._finalize_approval(t, "approved", state["approver"] or "User")
            win.destroy()
            self._process_next_approval()

        def do_reject(_e=None, reason="rejected"):
            if state["closed"]:
                return
            state["closed"] = True
            self.pending_queue.pop(0)
            self._finalize_approval(t, reason, "")
            win.destroy()
            self._process_next_approval()

        btn_accept = tk.Button(btn_row, text="Accept (Enter)", bg=OK, fg="#052e16",
                               relief="flat", font=("Segoe UI", 10, "bold"),
                               padx=16, pady=6, state="disabled", command=do_accept)
        btn_accept.pack(side="left", padx=(0, 10))
        btn_reject = tk.Button(btn_row, text="Reject (Esc)", bg=DANGER, fg="#ffffff",
                               relief="flat", font=("Segoe UI", 10, "bold"),
                               padx=16, pady=6, command=lambda: do_reject(reason="rejected"))
        btn_reject.pack(side="left")

        win.bind("<Return>", do_accept)
        win.bind("<Escape>", lambda e: do_reject(reason="rejected"))

        def unlock_accept(approver_name):
            state["verified"] = True
            state["approver"] = approver_name
            lbl_state.configure(text=f"✓ Face verified, {approver_name} — press Enter to accept", fg=OK)
            prog["value"] = 100
            btn_accept.configure(state="normal")
            self._show_pill_transfer(f"✓ Verified: {approver_name}")

        def check_pw(*_args):
            if self.face_store.check_password(pw_var.get()):
                unlock_accept("Password")

        pw_var.trace_add("write", check_pw)

        # Animate sweeping blue scan line
        def anim():
            if state["closed"]:
                return
            y = state["scan_y"] + state["scan_dir"]
            if y > 180 or y < 30:
                state["scan_dir"] *= -1
                y = state["scan_y"] + state["scan_dir"]
            state["scan_y"] = y
            try:
                canvas.coords(scan_line, 92, y, 208, y)
            except Exception:
                return
            win.after(40, anim)

        anim()

        # Timeout countdown (default 60s)
        timeout_ms = max(10, int(self.face_store.approval_timeout)) * 1000
        win.after(timeout_ms, lambda: do_reject(reason="expired"))

    def _finalize_approval(self, t, decision, approver_name):
        tid, fname = t["id"], t["filename"]
        if decision == "approved":
            try:
                self.pending_mgr.approve(tid, fname)
                self._log(f"↓ Received {fname}")
                self._show_pill_transfer(f"✓ {approver_name} approved {fname}", auto_hide_ms=2500)
            except Exception as e:
                self._log(f"✗ Move failed {fname}: {e}")
        else:
            self.pending_mgr.discard(tid)
            self._log(f"✕ {decision.capitalize()} {fname}")
            self._show_pill_transfer(f"✕ {decision.capitalize()} {fname}", auto_hide_ms=2000)

        def notify_relay():
            try:
                self.client.send_decision(tid, self.cfg.code, self.cfg.device_id, decision, approver_name)
                if decision == "approved":
                    self.client.ack(tid, self.cfg.code, self.cfg.device_id)
            except Exception:
                pass

        threading.Thread(target=notify_relay, daemon=True).start()


def main():
    if HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    FaceDropApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
