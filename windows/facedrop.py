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

APP_NAME = "FaceDrop"
VERSION = "1.0.0"

# ---- palette (zinc-950 / 21st.dev-inspired dark, flat, hairline borders) ----
BG = "#09090b"
PANEL = "#111114"
PANEL2 = "#18181c"
BORDER = "#27272a"
TEXT = "#fafafa"
MUTED = "#a1a1aa"
ACCENT = "#2dd4bf"
ACCENT_DARK = "#042f2e"
DANGER = "#f43f5e"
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
        self.ui_queue = queue.Queue()
        self.devices = []          # list of device dicts
        self.target = "all"        # "all" or device_id
        self.recent_files = []     # list of (direction, name)
        self._dock_mode = False    # True when enlarged into scrollable File Dock
        self._hide_after_id = None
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
                    w.dnd_bind("<<DropEnter>>", lambda e: self._bar_expand(True))
                    w.dnd_bind("<<DropLeave>>", lambda e: self._bar_expand(False))
                    w.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:
                pass

        # Pill is hidden by default when idle; shown only during transfer or when summoned.
        self._position_bar(False)
        self.bar_window.withdraw()

    def _position_bar(self, expanded=False):
        try:
            sw = self.bar_window.winfo_screenwidth()
            sh = self.bar_window.winfo_screenheight()
            if self._dock_mode:
                w, h = 480, 260
            elif expanded:
                w, h = 460, 92
            else:
                w, h = 460, 38
            x = (sw - w) // 2
            y = sh - h - 12
            self.bar_window.geometry(f"{w}x{h}+{x}+{y}")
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


def main():
    if HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    FaceDropApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
