#!/usr/bin/env python3
"""
Tests for FaceDrop Windows Face ID approval logic:
  - UnlockScanner (14 consecutive frames, unknown reset, person switch)
  - PBKDF2 password fallback hashing & verification
  - PendingManager (quarantine -> approve/move vs reject/delete)
  - Relay POST /transfers/{id}/decision endpoint
"""
import json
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "windows"))

from src.face_engine import (
    REQUIRED_FRAMES,
    PendingManager,
    UnlockScanner,
    hash_password,
    verify_password,
)


class TestUnlockScanner(unittest.TestCase):
    def test_sustained_match_verifies_on_14th_frame(self):
        s = UnlockScanner(required_frames=REQUIRED_FRAMES)
        for i in range(1, REQUIRED_FRAMES):
            res = s.update("Alice")
            self.assertFalse(res["verified"])
            self.assertEqual(res["count"], i)
        res = s.update("Alice")
        self.assertTrue(res["verified"])
        self.assertEqual(res["name"], "Alice")
        self.assertEqual(res["progress"], 1.0)

    def test_unknown_or_no_face_resets_progress(self):
        s = UnlockScanner(required_frames=14)
        for _ in range(10):
            s.update("Alice")
        self.assertEqual(s.count, 10)
        res = s.update(None)
        self.assertEqual(res["count"], 0)
        self.assertFalse(res["verified"])
        self.assertEqual(res["progress"], 0.0)

    def test_switching_person_restarts_count(self):
        s = UnlockScanner(required_frames=14)
        for _ in range(9):
            s.update("Alice")
        res = s.update("Bob")
        self.assertEqual(res["name"], "Bob")
        self.assertEqual(res["count"], 1)
        self.assertFalse(res["verified"])


class TestPasswordFallback(unittest.TestCase):
    def test_pbkdf2_hash_and_verify(self):
        h = hash_password("s3cr3t-pass!")
        self.assertTrue(h.startswith("pbkdf2$"))
        self.assertTrue(verify_password("s3cr3t-pass!", h))
        self.assertFalse(verify_password("wrong-pass", h))
        self.assertFalse(verify_password("", h))


class TestPendingManager(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="facedrop_pending_test_")
        self.pending = os.path.join(self.tmp, "pending")
        self.downloads = os.path.join(self.tmp, "downloads")
        self.mgr = PendingManager(pending_dir=self.pending, save_dir=self.downloads)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_approve_moves_file_from_pending_to_downloads(self):
        staged = self.mgr.stage_path("t1", "report.pdf")
        with open(staged, "wb") as f:
            f.write(b"pdf-data")

        # Not in Downloads yet
        self.assertFalse(os.path.exists(os.path.join(self.downloads, "report.pdf")))
        self.assertTrue(self.mgr.exists("t1", "report.pdf"))

        dest = self.mgr.approve("t1", "report.pdf")
        self.assertTrue(os.path.exists(dest))
        self.assertFalse(self.mgr.exists("t1", "report.pdf"))
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"pdf-data")

    def test_reject_or_expire_deletes_pending_file(self):
        staged = self.mgr.stage_path("t2", "secret.zip")
        with open(staged, "wb") as f:
            f.write(b"zip-data")

        self.mgr.discard("t2")
        self.assertFalse(self.mgr.exists("t2", "secret.zip"))
        self.assertFalse(os.path.exists(os.path.join(self.downloads, "secret.zip")))


class TestRelayDecisionEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.tmpdir = tempfile.mkdtemp(prefix="facedrop_dec_test_")
        env = os.environ.copy()
        env["PORT"] = str(cls.port)
        env["FACEDROP_DATA_DIR"] = cls.tmpdir
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "relay", "server.py")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{cls.base}/health", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Relay did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def _post(self, path, payload):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())

    def test_decision_approved_and_rejected(self):
        _, pc = self._post("/register", {"code": "DEC1", "name": "PC", "platform": "windows"})
        _, phone = self._post("/register", {"code": "DEC1", "name": "Phone", "platform": "android"})
        _, tr = self._post("/transfers", {
            "code": "DEC1",
            "from_device": phone["device_id"],
            "to_device": pc["device_id"],
            "filename": "photo.jpg",
            "size": 10,
            "sha256": "",
        })
        st, res = self._post(f"/transfers/{tr['id']}/decision", {
            "code": "DEC1",
            "device_id": pc["device_id"],
            "decision": "approved",
            "approver_name": "Alice",
        })
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["decision"], "approved")
        self.assertEqual(res["approver_name"], "Alice")

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post(f"/transfers/{tr['id']}/decision", {
                "code": "DEC1",
                "device_id": pc["device_id"],
                "decision": "invalid",
            })
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
