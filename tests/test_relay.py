#!/usr/bin/env python3
"""
Automated protocol tests for the FaceDrop relay server.

Run:  python3 -m unittest discover -s tests -v
"""
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import json
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY_SCRIPT = os.path.join(ROOT, "relay", "server.py")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RelayClient:
    def __init__(self, base_url):
        self.base = base_url.rstrip("/")

    def _post_json(self, path, payload):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())

    def _get_json(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.status, json.loads(r.read().decode())

    def health(self):
        return self._get_json("/health")

    def register(self, code, name, platform):
        return self._post_json("/register", {"code": code, "name": name, "platform": platform})

    def devices(self, code, device_id):
        return self._get_json(f"/devices?code={code}&device_id={device_id}")

    def create_transfer(self, code, from_device, to_device, filename, size, sha256):
        return self._post_json("/transfers", {
            "code": code,
            "from_device": from_device,
            "to_device": to_device,
            "filename": filename,
            "size": size,
            "sha256": sha256,
        })

    def upload(self, tid, data: bytes):
        req = urllib.request.Request(
            f"{self.base}/transfers/{tid}/upload",
            data=data,
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(data))},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())

    def inbox(self, code, device_id):
        return self._get_json(f"/inbox?code={code}&device_id={device_id}")

    def download(self, tid, code, device_id):
        url = f"{self.base}/transfers/{tid}/download?code={code}&device_id={device_id}"
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read(), r.headers.get("X-Sha256", "")

    def ack(self, tid, code, device_id):
        return self._post_json(f"/transfers/{tid}/ack", {"code": code, "device_id": device_id})


class TestFaceDropRelay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _free_port()
        cls.tmpdir = tempfile.mkdtemp(prefix="facedrop_test_data_")
        env = os.environ.copy()
        env["PORT"] = str(cls.port)
        env["FACEDROP_DATA_DIR"] = cls.tmpdir
        cls.proc = subprocess.Popen(
            [sys.executable, RELAY_SCRIPT],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.client = RelayClient(cls.base)

        # Wait until /health responds
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                status, data = cls.client.health()
                if status == 200 and data.get("ok"):
                    return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Relay server did not start in time")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_two_devices_same_room_and_pc_to_phone_transfer(self):
        code = "ROOM42"
        _, pc = self.client.register(code, "Windows-PC", "windows")
        _, phone = self.client.register(code, "Pixel-9", "android")

        self.assertIn("device_id", pc)
        self.assertIn("token", pc)
        self.assertIn("device_id", phone)

        # Both devices see each other
        status, devs = self.client.devices(code, pc["device_id"])
        self.assertEqual(status, 200)
        names = {d["name"] for d in devs}
        self.assertEqual(names, {"Windows-PC", "Pixel-9"})

        # PC -> phone transfer
        payload = b"hello from FaceDrop PC to phone!\n" * 10
        sha = _sha256_bytes(payload)
        status, tr = self.client.create_transfer(
            code, pc["device_id"], phone["device_id"], "note.txt", len(payload), sha
        )
        self.assertEqual(status, 201)
        tid = tr["id"]

        status, up = self.client.upload(tid, payload)
        self.assertEqual(status, 200)
        self.assertTrue(up["ok"])
        self.assertTrue(up["sha256_ok"])

        # Phone sees it in inbox; PC does not
        _, phone_inbox = self.client.inbox(code, phone["device_id"])
        _, pc_inbox = self.client.inbox(code, pc["device_id"])
        self.assertEqual(len(phone_inbox), 1)
        self.assertEqual(phone_inbox[0]["filename"], "note.txt")
        self.assertEqual(len(pc_inbox), 0)

        # Phone downloads and verifies SHA-256
        status, body, xsha = self.client.download(tid, code, phone["device_id"])
        self.assertEqual(status, 200)
        self.assertEqual(body, payload)
        self.assertEqual(xsha, sha)

        # Phone acks -> removed from inbox
        status, ack = self.client.ack(tid, code, phone["device_id"])
        self.assertEqual(status, 200)
        self.assertTrue(ack["ok"])
        _, phone_inbox_after = self.client.inbox(code, phone["device_id"])
        self.assertEqual(len(phone_inbox_after), 0)

    def test_wrong_code_isolation(self):
        _, alice = self.client.register("ALICE1", "Alice-PC", "windows")
        _, eve = self.client.register("EVE999", "Eve-Phone", "android")

        payload = b"top secret"
        _, tr = self.client.create_transfer(
            "ALICE1", alice["device_id"], "all", "secret.txt", len(payload), _sha256_bytes(payload)
        )
        self.client.upload(tr["id"], payload)

        # Eve cannot see Alice's room inbox
        _, eve_inbox = self.client.inbox("EVE999", eve["device_id"])
        self.assertEqual(len(eve_inbox), 0)

        # Eve cannot impersonate Alice's room with her device_id
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.client.inbox("ALICE1", eve["device_id"])
        self.assertEqual(ctx.exception.code, 401)

        # Eve cannot download Alice's transfer
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.client.download(tr["id"], "EVE999", eve["device_id"])
        self.assertEqual(ctx.exception.code, 404)

    def test_folder_as_zip_transfer(self):
        code = "ZIPRM1"
        _, sender = self.client.register(code, "Sender-PC", "windows")
        _, receiver = self.client.register(code, "Receiver-Phone", "android")

        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "photos")
            os.makedirs(os.path.join(folder, "sub"))
            with open(os.path.join(folder, "a.txt"), "w") as f:
                f.write("alpha")
            with open(os.path.join(folder, "sub", "b.txt"), "w") as f:
                f.write("beta")

            zip_path = os.path.join(d, "photos.zip")
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
                for root, _dirs, files in os.walk(folder):
                    for name in files:
                        full = os.path.join(root, name)
                        z.write(full, os.path.relpath(full, folder))

            with open(zip_path, "rb") as f:
                data = f.read()

            sha = _sha256_bytes(data)
            _, tr = self.client.create_transfer(
                code, sender["device_id"], receiver["device_id"], "photos.zip", len(data), sha
            )
            self.client.upload(tr["id"], data)

            _, inbox = self.client.inbox(code, receiver["device_id"])
            self.assertEqual(len(inbox), 1)
            self.assertEqual(inbox[0]["filename"], "photos.zip")

            _, got, _ = self.client.download(tr["id"], code, receiver["device_id"])
            self.assertEqual(_sha256_bytes(got), sha)

            out_zip = os.path.join(d, "received.zip")
            with open(out_zip, "wb") as f:
                f.write(got)
            with zipfile.ZipFile(out_zip, "r") as z:
                self.assertEqual(sorted(z.namelist()), ["a.txt", "sub/b.txt"])
                self.assertEqual(z.read("a.txt").decode(), "alpha")
                self.assertEqual(z.read("sub/b.txt").decode(), "beta")


if __name__ == "__main__":
    unittest.main()
