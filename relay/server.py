#!/usr/bin/env python3
"""
FaceDrop relay server — Python standard library ONLY (no pip installs).

Rooms are keyed by the pairing code. The pairing code IS the room password:
anyone who knows the relay URL + code can join that room (see README).

Endpoints
---------
POST /register                  {code, name, platform} -> {device_id, token, ...}
GET  /devices?code=&device_id=  -> [{device_id, name, platform, last_seen, online}]
POST /transfers                 {code, from_device, to_device, filename, size,
                                 sha256, content_type} -> {id, ...}
POST /transfers/{id}/upload     raw file body -> {ok, sha256_ok}
GET  /inbox?code=&device_id=    -> [transfer, ...] ready for this device
GET  /transfers/{id}/download?code=&device_id= -> raw file bytes
POST /transfers/{id}/ack        {code, device_id} -> {ok}
GET  /health                    -> {ok: true, ...}

Run:  PORT=8765 python3 server.py        (listens on 0.0.0.0:$PORT)
"""
import hashlib
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

PORT = int(os.environ.get("PORT", "8765"))
DATA_DIR = os.environ.get("FACEDROP_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
TRANSFER_TTL = int(os.environ.get("FACEDROP_TTL_SECONDS", str(24 * 3600)))   # delete after 24h
ACKED_TTL = int(os.environ.get("FACEDROP_ACKED_TTL_SECONDS", "3600"))        # delete 1h after ack
ONLINE_WINDOW = 90  # seconds since last_seen to count as "online"

os.makedirs(DATA_DIR, exist_ok=True)

_lock = threading.Lock()
_devices = {}    # device_id -> {device_id, token, code, name, platform, last_seen, created}
_transfers = {}  # id -> {id, code, from_device, to_device, filename, size, sha256,
                 #        content_type, status, created, uploaded_at, acked_by[], path}
_room_otps = {}  # code -> active 6-digit one-time verification code (consumed on use)


def _gen_otp():
    import secrets
    return f"{secrets.randbelow(1000000):06d}"


def _now():
    return time.time()


def _norm_code(code):
    return (code or "").strip().upper()


def _cleanup_loop():
    while True:
        time.sleep(3600)
        cutoff = _now() - TRANSFER_TTL
        acked_cutoff = _now() - ACKED_TTL
        with _lock:
            dead = []
            for tid, t in list(_transfers.items()):
                if t["created"] < cutoff:
                    dead.append(tid)
                elif t.get("acked_at") and t["acked_at"] < acked_cutoff:
                    dead.append(tid)
            for tid in dead:
                t = _transfers.pop(tid, None)
                if t and t.get("path"):
                    try:
                        os.remove(t["path"])
                    except OSError:
                        pass
            # forget devices unseen for 7 days
            for did, d in list(_devices.items()):
                if d["last_seen"] < _now() - 7 * 24 * 3600:
                    _devices.pop(did, None)


threading.Thread(target=_cleanup_loop, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server_version = "FaceDropRelay/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- helpers ----------
    def log_message(self, fmt, *args):  # quieter logs
        print(f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]} {fmt % args}")

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode() or "{}")
        except Exception:
            return {}

    def _query(self):
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _touch(self, device_id):
        with _lock:
            d = _devices.get(device_id)
            if d:
                d["last_seen"] = _now()
                return d
        return None

    def _check_device(self, code, device_id):
        """Return device dict if device_id belongs to room `code`, else None."""
        if not device_id:
            return None
        with _lock:
            d = _devices.get(device_id)
            if d and d["code"] == _norm_code(code):
                d["last_seen"] = _now()
                return dict(d)
        return None

    # ---------- routing ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = self._query()

        if path == "/health":
            with _lock:
                n_dev, n_tr = len(_devices), len(_transfers)
            return self._send_json({"ok": True, "service": "facedrop-relay",
                                    "devices": n_dev, "transfers": n_tr, "time": _now()})

        if path == "/devices":
            code = _norm_code(q.get("code", ""))
            dev = self._check_device(code, q.get("device_id", ""))
            if not dev:
                return self._send_json({"error": "unknown device for this code"}, 401)
            with _lock:
                peers = [{"device_id": d["device_id"], "name": d["name"],
                          "platform": d["platform"], "last_seen": d["last_seen"],
                          "lan_url": d.get("lan_url", ""),
                          "online": (_now() - d["last_seen"]) < ONLINE_WINDOW}
                         for d in _devices.values() if d["code"] == code]
            return self._send_json(peers)

        if path == "/inbox":
            code = _norm_code(q.get("code", ""))
            device_id = q.get("device_id", "")
            dev = self._check_device(code, device_id)
            if not dev:
                return self._send_json({"error": "unknown device for this code"}, 401)
            with _lock:
                items = [self._public(t) for t in _transfers.values()
                         if t["code"] == code and t["status"] == "ready"
                         and t["from_device"] != device_id
                         and (t["to_device"] == "all" or t["to_device"] == device_id)
                         and device_id not in t["acked_by"]]
            items.sort(key=lambda t: t["created"])
            return self._send_json(items)

        if path.startswith("/transfers/") and path.endswith("/download"):
            tid = unquote(path.split("/")[2])
            code = _norm_code(q.get("code", ""))
            device_id = q.get("device_id", "")
            if not self._check_device(code, device_id):
                return self._send_json({"error": "unknown device for this code"}, 401)
            with _lock:
                t = _transfers.get(tid)
                if not t or t["code"] != code or t["status"] != "ready":
                    return self._send_json({"error": "transfer not found"}, 404)
                if not (t["to_device"] == "all" or t["to_device"] == device_id or t["from_device"] == device_id):
                    return self._send_json({"error": "not for this device"}, 403)
                path_file, fname, sha = t["path"], t["filename"], t["sha256"]
            if not path_file or not os.path.exists(path_file):
                return self._send_json({"error": "file missing"}, 410)
            size = os.path.getsize(path_file)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("X-Sha256", sha)
            self.end_headers()
            with open(path_file, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        return self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/register":
            body = self._read_json()
            code = _norm_code(body.get("code", ""))
            if not code:
                return self._send_json({"error": "code required"}, 400)
            provided_otp = (body.get("otp") or "").strip()
            name = (body.get("name") or "Device").strip()[:64] or "Device"
            platform = (body.get("platform") or "unknown").strip()[:32]
            lan_url = (body.get("lan_url") or "").strip()[:128]
            device_id = uuid.uuid4().hex
            token = uuid.uuid4().hex
            with _lock:
                existing_in_room = [d for d in _devices.values() if d["code"] == code]
                if not existing_in_room:
                    # First device in the room becomes host and receives a 6-digit one-time code
                    otp_out = _gen_otp()
                    _room_otps[code] = otp_out
                    role = "host"
                else:
                    # If caller supplies an OTP (or server enforces it), verify & consume once
                    require_otp = os.environ.get("FACEDROP_REQUIRE_OTP", "0") == "1"
                    expected = _room_otps.get(code)
                    if provided_otp or require_otp:
                        if not expected or provided_otp != expected:
                            return self._send_json({"error": "invalid or already-used one-time code"}, 403)
                        # Consume OTP so it can only be used once
                        _room_otps.pop(code, None)
                    otp_out = None
                    role = "peer"
                _devices[device_id] = {"device_id": device_id, "token": token, "code": code,
                                       "name": name, "platform": platform,
                                       "lan_url": lan_url,
                                       "last_seen": _now(), "created": _now()}
            resp = {"device_id": device_id, "token": token, "code": code,
                    "name": name, "platform": platform, "role": role}
            if otp_out:
                resp["otp"] = otp_out
                resp["qr_payload"] = f"facedrop://pair?code={code}&otp={otp_out}"
            return self._send_json(resp)

        if path == "/rooms/new_otp":
            body = self._read_json()
            code = _norm_code(body.get("code", ""))
            device_id = body.get("device_id", "")
            if not self._check_device(code, device_id):
                return self._send_json({"error": "unknown device for this code"}, 401)
            with _lock:
                otp_out = _gen_otp()
                _room_otps[code] = otp_out
            return self._send_json({"code": code, "otp": otp_out,
                                    "qr_payload": f"facedrop://pair?code={code}&otp={otp_out}"})

        if path == "/transfers":
            body = self._read_json()
            code = _norm_code(body.get("code", ""))
            from_device = body.get("from_device", "")
            if not self._check_device(code, from_device):
                return self._send_json({"error": "unknown sender device"}, 401)
            to_device = body.get("to_device") or "all"
            filename = os.path.basename(body.get("filename") or "file")
            if not filename:
                return self._send_json({"error": "filename required"}, 400)
            try:
                size = int(body.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            sha = (body.get("sha256") or "").lower()
            tid = uuid.uuid4().hex
            with _lock:
                _transfers[tid] = {"id": tid, "code": code, "from_device": from_device,
                                   "to_device": to_device, "filename": filename,
                                   "size": size, "sha256": sha,
                                   "content_type": body.get("content_type") or "application/octet-stream",
                                   "status": "pending_upload", "created": _now(),
                                   "uploaded_at": None, "acked_by": [], "acked_at": None,
                                   "path": None}
            return self._send_json({"id": tid, "status": "pending_upload"}, 201)

        if path.startswith("/transfers/") and path.endswith("/upload"):
            tid = unquote(path.split("/")[2])
            with _lock:
                t = _transfers.get(tid)
            if not t:
                return self._send_json({"error": "transfer not found"}, 404)
            length = int(self.headers.get("Content-Length") or 0)
            dest = os.path.join(DATA_DIR, tid + ".bin")
            h = hashlib.sha256()
            written = 0
            with open(dest, "wb") as f:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
            digest = h.hexdigest()
            sha_ok = (not t["sha256"]) or (digest == t["sha256"])
            with _lock:
                t["path"] = dest
                t["size"] = written
                t["status"] = "ready"
                t["uploaded_at"] = _now()
                if not t["sha256"]:
                    t["sha256"] = digest
            return self._send_json({"ok": True, "id": tid, "sha256": digest, "sha256_ok": sha_ok})

        if path.startswith("/transfers/") and path.endswith("/decision"):
            tid = unquote(path.split("/")[2])
            body = self._read_json()
            code = _norm_code(body.get("code", ""))
            device_id = body.get("device_id", "")
            decision = (body.get("decision") or "").strip().lower()
            approver_name = (body.get("approver_name") or "").strip()[:64]
            if decision not in ("approved", "rejected", "expired"):
                return self._send_json({"error": "decision must be approved, rejected, or expired"}, 400)
            if not self._check_device(code, device_id):
                return self._send_json({"error": "unknown device"}, 401)
            with _lock:
                t = _transfers.get(tid)
                if not t or t["code"] != code:
                    return self._send_json({"error": "transfer not found"}, 404)
                t["decision"] = decision
                t["approver_name"] = approver_name
                t["decided_at"] = _now()
            return self._send_json({"ok": True, "id": tid, "decision": decision, "approver_name": approver_name})

        if path.startswith("/transfers/") and path.endswith("/ack"):
            tid = unquote(path.split("/")[2])
            body = self._read_json()
            code = _norm_code(body.get("code", ""))
            device_id = body.get("device_id", "")
            if not self._check_device(code, device_id):
                return self._send_json({"error": "unknown device"}, 401)
            with _lock:
                t = _transfers.get(tid)
                if not t or t["code"] != code:
                    return self._send_json({"error": "transfer not found"}, 404)
                if device_id not in t["acked_by"]:
                    t["acked_by"].append(device_id)
                # Single-recipient: delete bookkeeping once acked.
                # Broadcast: keep until every other known device acked (or TTL).
                if t["to_device"] != "all":
                    t["acked_at"] = _now()
                else:
                    others = [d["device_id"] for d in _devices.values()
                              if d["code"] == code and d["device_id"] != t["from_device"]]
                    if others and all(o in t["acked_by"] for o in others):
                        t["acked_at"] = _now()
            return self._send_json({"ok": True})

        return self._send_json({"error": "not found"}, 404)

    @staticmethod
    def _public(t):
        return {"id": t["id"], "from_device": t["from_device"], "to_device": t["to_device"],
                "filename": t["filename"], "size": t["size"], "sha256": t["sha256"],
                "content_type": t["content_type"], "status": t["status"],
                "created": t["created"], "uploaded_at": t["uploaded_at"]}


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"FaceDrop relay listening on 0.0.0.0:{PORT}  (data dir: {DATA_DIR})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
