# FaceDrop relay server

Python **standard library only** — no `pip install` needed.

## Run locally (same-WiFi / LAN mode)

```bash
cd relay
python server.py            # listens on 0.0.0.0:8765
```

Find your PC's LAN IP (Windows: `ipconfig`, look for IPv4 like `192.168.1.20`),
then on the phone use relay URL `http://192.168.1.20:8765`.
Check it's up: open `http://192.168.1.20:8765/health` in a browser → `{"ok": true, ...}`.

## Deploy free (different WiFis / cellular)

**Render (free tier):** push this repo to GitHub → Render → New → Web Service →
pick the repo, set **Root Directory** to `relay`, **Start Command** to
`python server.py`. Render sets `$PORT` automatically; the server reads it.
Your relay URL will be like `https://facedrop-relay.onrender.com`.
(`render.yaml` in this folder does the same via Blueprint.)

**Railway:** New Project → Deploy from GitHub repo → set start command
`python server.py` with root directory `relay`. Railway also sets `$PORT`.

Note: free tiers sleep when idle — the first request after a while can take
~30–60s to wake. That's normal.

## Endpoints

| Method | Path | Body / query |
|---|---|---|
| POST | `/register` | `{code, name, platform}` → `{device_id, token}` |
| GET | `/devices` | `?code=&device_id=` |
| POST | `/transfers` | `{code, from_device, to_device, filename, size, sha256}` → `{id}` |
| POST | `/transfers/{id}/upload` | raw file body |
| GET | `/inbox` | `?code=&device_id=` |
| GET | `/transfers/{id}/download` | `?code=&device_id=` → raw bytes |
| POST | `/transfers/{id}/ack` | `{code, device_id}` |
| GET | `/health` | — |

Files are stored on disk under `relay/data/` and deleted automatically:
24h after creation, or 1h after the recipient acks. SHA-256 is verified on
upload and again by the receiver after download.

⚠️ **Security:** the pairing code is the room password. Anyone with the relay
URL + code can join the room and see/send files. Use a random 6-character
code and don't share it.
