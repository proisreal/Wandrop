<div align="center">

<img src="docs/facedrop-hero.png" alt="FaceDrop — Cross-Platform AirDrop with Face ID Approval" width="100%" />

# FaceDrop

**AirDrop-style file sharing for Windows, Arch Linux (Hyprland), Android & Web.**  
Fast direct **same-Wi-Fi** transfers with automatic **cloud relay** fallback — gated by **Windows Face ID approval**.

![Python](https://img.shields.io/badge/Python-3.11+-3b82f6?style=flat-square&logo=python&logoColor=white)
![Kotlin](https://img.shields.io/badge/Android-Kotlin%20%7C%20API%2024--35-22c55e?style=flat-square&logo=android&logoColor=white)
![Arch Linux](https://img.shields.io/badge/Linux-Arch%20%2B%20Hyprland-2dd4bf?style=flat-square&logo=archlinux&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-10%2F10%20passing-22c55e?style=flat-square)
![License](https://img.shields.io/badge/Relay-Free%20%26%20Stdlib--Only-f59e0b?style=flat-square)

</div>

---

## Features

| Platform | Highlights |
| :--- | :--- |
| **Windows** (`windows/`) | Dark Windows-FaceID theme, top-centre **Dynamic Notch** (appears only when dragging a file or transferring), compact outward wave rings, right-click **Summon File Dock** (scrollable history), Explorer drag-and-drop (`tkinterdnd2`), folder-as-zip, **Face Scan Approval** (14-frame `UnlockScanner`, oval guide, PBKDF2 password fallback, 60s timeout). |
| **Arch Linux + Hyprland** (`linux/`) | Reuses the full Windows core with XDG-native paths (`~/.config/FaceDrop`, `~/Downloads/FaceDrop`, `~/.local/share/FaceDrop/pending`), native `notify-send` notifications, `install_arch.sh`, and copy-paste `hyprland.conf.snippet` rules. |
| **Android** (`android/`) | Native Kotlin (`minSdk 24`, `targetSdk 35`), dark card UI, **Share → FaceDrop** background upload target, multi-device chooser dialog, **Volume-Up edge slidebar** for recently received files, foreground `ReceiverService` + `BootReceiver`, battery-optimization button. |
| **Relay Server** (`relay/`) | Zero-dependency Python stdlib HTTP server. Same-Wi-Fi LAN discovery (`lan_url`), room isolation by pairing code, SHA-256 verification, single-use OTP / QR payload (`POST /rooms/new_otp`), decision endpoint (`POST /transfers/{id}/decision`), auto cleanup (24h TTL / 1h post-ack). |
| **Web Fallback** (`web/`) | Single-file `index.html` (no build step) with the **Dynamic Notch Activity Indicator**, drag-and-drop dropzone, and auto-download while open. |

---

## Project Structure

```text
Wandrop/
├── windows/     # Windows desktop app (Dynamic Notch, File Dock, Face ID approval)
│   └── src/     # face_engine.py (UnlockScanner, PBKDF2, PendingManager, OpenCV LBPH)
├── linux/       # Arch Linux + Hyprland port (run.sh, install_arch.sh, window rules)
├── android/     # Native Kotlin Android Studio project (Share target + ReceiverService)
├── relay/       # Zero-dependency Python relay server (Render / Railway / LAN)
├── web/         # Single-file browser fallback (index.html)
├── tests/       # Automated relay + Face ID approval tests (10/10 passing)
└── docs/        # README imagery
```

---

## Security Note

> **The pairing code is the room password.** Anyone who knows both the **relay URL** and the **pairing code** can join that room, view connected devices, and send/receive files in it.
> - Use a random 6+ character pairing code and never share it publicly.
> - For extra protection, set `FACEDROP_REQUIRE_OTP=1` on the relay to require a single-use 6-digit verification code (`POST /rooms/new_otp`) for every joining peer.
> - On Windows/Linux, keep **Require face scan to accept incoming files** enabled so incoming files stay quarantined until approved by face or PBKDF2 password.

---

## Step-by-Step Installation

### 1. Download the Repository

```bash
git clone https://github.com/proisreal/Wandrop.git
cd Wandrop
```
*(Or click **Code → Download ZIP** on GitHub and extract it.)*

---

### 2. Set Up the Relay Server (Free)

#### Option A — Same Wi-Fi / LAN mode (no cloud account needed)
```bash
cd relay
python3 server.py          # listens on 0.0.0.0:8765
```
Find your PC's local IP (`ipconfig` on Windows, `ip addr` on Linux — e.g. `192.168.1.20`).  
Verify it is running by opening `http://192.168.1.20:8765/health` → `{"ok": true, ...}`.

#### Option B — Different Wi-Fis / Cellular (free Render or Railway)
- **Render:** Push/fork this repo → **New → Web Service** → select the repo → set **Root Directory** to `relay` and **Start Command** to `python server.py` (or use `relay/render.yaml`). Your relay URL will look like `https://your-service.onrender.com`.
- **Railway:** **New Project → Deploy from GitHub** → set **Root Directory** to `relay` and **Start Command** to `python server.py` (uses `relay/Procfile`).

*(Free cloud tiers sleep when idle; the first transfer after idle may take ~30–60s to wake.)*

---

### 3. Windows App

1. Install **Python 3.11+** from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"**).
2. Open the `windows` folder and run:
   ```bat
   run.bat
   ```
   This installs `tkinterdnd2` for Explorer drag-and-drop and launches FaceDrop.
3. Enter your **Relay URL**, **Pairing code**, and **Device name**, then click **Connect**.
4. **How to use:**
   - **Send:** Hold/drag any file or folder to the **top-centre notch** — it appears with subtle outward wave rings and sends immediately on release (folders are zipped automatically).
   - **History:** Right-click anywhere → **Summon File Dock** to open the scrollable transfer history.
   - **Receive:** When **Face Scan Approval** is ON, incoming files are quarantined in `%LOCALAPPDATA%\FaceDrop\pending\` until you verify your face (14 consecutive frames) or enter your FaceID password, then press **Enter** / **Accept**.
5. **Optional — Build standalone `FaceDrop.exe`:**
   ```bat
   build_exe.bat
   ```
   Outputs `windows\dist\FaceDrop.exe`.
6. **Optional — Start automatically at login:**
   ```bat
   install_autostart.bat
   ```
   *(Remove later with `python windows\autostart.py --remove`.)*

---

### 4. Arch Linux + Hyprland

1. Make the scripts executable and run the installer:
   ```bash
   chmod +x linux/run.sh linux/install_arch.sh
   ./linux/install_arch.sh
   ```
   This installs `python`, `tk`, and `libnotify` via `pacman`, optionally installs `tkinterdnd2`, and creates `~/.config/autostart/facedrop.desktop`.
2. *(Optional for camera Face ID)*:
   ```bash
   sudo pacman -S --needed python-opencv
   ```
3. Add the window rules from `linux/hyprland.conf.snippet` to `~/.config/hypr/hyprland.conf` so the **Dynamic Notch** and **Face Scan Approval** window float and pin cleanly on top.
4. Launch FaceDrop:
   ```bash
   ./linux/run.sh
   ```
- **Config & Face ID data:** `~/.config/FaceDrop/`
- **Pending/quarantine folder:** `~/.local/share/FaceDrop/pending/`
- **Approved downloads:** `~/Downloads/FaceDrop/`

---

### 5. Android App

#### Option A — Download the pre-built APK from GitHub Actions
1. Go to the repo's **Actions** tab → **Build Android APK**.
2. Open the latest green run on `main`.
3. Under **Artifacts**, download **`FaceDrop-debug-apk`**, unzip it, and install `app-debug.apk`.

#### Option B — Build in Android Studio
1. Open **Android Studio** → **Open** → select the `android/` folder.
2. Wait for Gradle sync (`minSdk 24`, `targetSdk 35`, zero third-party runtime deps).
3. Click **Run ▶** to install on your phone.

#### First-time setup on Android
1. Open **FaceDrop** once → enter the same **Relay URL** and **Pairing code** → tap **Connect**.
2. Tap **Disable battery optimization** so Android doesn't kill `ReceiverService`.
3. **Send:** From Gallery, Files, WhatsApp, or your browser, tap **Share → FaceDrop**. If 2+ devices are connected, a chooser dialog lets you pick the recipient.
4. **Receive:** Incoming files trigger a notification and auto-save to `Downloads/FaceDrop`.
5. **Recent files:** Pull left from the slim edge handle aligned at the **Volume Up** key position.

---

### 6. Web Fallback (Any Browser)

Open `web/index.html` directly in any phone or desktop browser — no build step required. Enter your relay URL and pairing code, click **Connect**, drop files to send, and incoming files auto-download while the page stays open.

---

## Run Automated Tests

```bash
python3 -m unittest discover -s tests -v
```
Tests verify:
- Two devices in one room, PC → phone transfer, SHA-256 verification, and ack
- Wrong-code room isolation
- Folder-as-zip transfer
- `UnlockScanner` (14 consecutive frames, unknown/no-face reset, person switch)
- PBKDF2 password fallback
- `PendingManager` (quarantine → approve/move vs reject/expire delete)
- Relay `POST /transfers/{id}/decision` endpoint
