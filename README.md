# FaceDrop

AirDrop-style file sharing for **Windows** and **Android** — works on the same Wi-Fi **and** across different Wi-Fis / cellular data via a lightweight Python relay server.

## Project structure

```
windows/   Python + Tkinter desktop app (drop bar, background receiver, .bat launchers)
android/   Native Kotlin Android Studio project (Share target + background ReceiverService)
relay/     Zero-dependency Python stdlib relay server (Render/Railway ready)
web/       Single-file browser fallback (index.html, no build step)
tests/     Automated relay protocol tests
```

## Security note

> **The pairing code is the room password.** Anyone who knows both the **relay URL** and the **pairing code** can join that room, list devices, and send/receive files in it. Pick a random 6+ character code and don't share it publicly.

---

## 1. Deploy the relay server

### Option A — Same Wi-Fi / LAN mode (no cloud needed)
```bash
cd relay
python server.py          # listens on 0.0.0.0:8765
```
Find your PC's LAN IP (`ipconfig` on Windows, look for IPv4 like `192.168.1.20`).
Use `http://192.168.1.20:8765` as the relay URL on all devices.
Verify: open `http://192.168.1.20:8765/health` → `{"ok": true, ...}`.

### Option B — Different Wi-Fis / cellular (free Render or Railway)
**Render:** push this repo to GitHub → Render → New → Web Service → pick this repo, set **Root Directory** to `relay`, **Start Command** to `python server.py`. (Or use `relay/render.yaml` as a Blueprint.)
Your relay URL will be `https://your-service.onrender.com`.

**Railway:** New Project → Deploy from GitHub → set root directory `relay` and start command `python server.py` (uses `relay/Procfile`).

Free tiers sleep when idle; the first request after idle may take ~30–60s to wake.

---

## 2. Windows app

Requires Python 3.11+.

```bat
cd windows
run.bat
```
- Installs `tkinterdnd2` for real Windows Explorer drag-and-drop onto the bottom drop bar (falls back to **Choose Files…** if unavailable).
- Enter your **Relay URL**, **Pairing code**, and **Device name**, then click **Connect**.
- Closing the main window hides it to the slim always-on-top **drop bar** at the bottom-centre of the screen.
- Drag files or folders onto the bar → it expands → release to send immediately (folders are zipped automatically).
- Right-click the drop bar for **Open / Choose Files… / Quit**.
- Incoming files auto-save to `%USERPROFILE%\Downloads\FaceDrop`.

### Build a standalone EXE
```bat
cd windows
build_exe.bat
```
Outputs `windows\dist\FaceDrop.exe`.

### Start automatically at login
```bat
cd windows
install_autostart.bat
```
To remove: `python windows\autostart.py --remove`.

---

## 3. Android app (Android Studio)

This environment does not have the Android SDK installed, so the APK cannot be compiled here. The complete Android Studio project is in `android/` — **one Run click in Android Studio builds and installs it**.

1. Open **Android Studio** → **Open** → select the `android/` folder.
2. Let Gradle sync (uses `minSdk 24`, `targetSdk 35`, zero third-party runtime dependencies).
3. Click **Run ▶** to install on your phone.
4. Open **FaceDrop** once → enter the same **Relay URL** and **Pairing code** → tap **Connect**.
5. Tap **Allow background receiving** to disable battery optimization so Android doesn't kill `ReceiverService`.
6. From Gallery, Files, WhatsApp, or your browser: **Share → FaceDrop**. It uploads automatically and closes.
7. Incoming files auto-save to `Downloads/FaceDrop`. After a phone reboot, `BootReceiver` restarts `ReceiverService` automatically.

---

## 4. Web fallback (any browser)

Open `web/index.html` directly in a phone or desktop browser (no build step). Enter the relay URL and pairing code, click **Connect**, send files, and received files auto-download while the page stays open.

---

## 5. Run the automated tests

```bash
python3 -m unittest discover -s tests -v
```
Tests cover: two devices in one room, PC → phone file transfer with SHA-256 verification and ack, wrong-code isolation, and folder-as-zip transfer.
