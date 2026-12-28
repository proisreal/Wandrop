"""
FaceDrop Windows Face ID engine, UnlockScanner, PBKDF2 password fallback,
and pending/quarantine transfer manager.

All recognition logic uses OpenCV (Haar cascade + LBPH) when installed, and
degrades gracefully when cv2 is absent so UI and unit tests run anywhere.
"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import time

try:
    import cv2
    import numpy as np
    HAS_CV2 = True
except Exception:
    cv2 = None
    np = None
    HAS_CV2 = False

REQUIRED_FRAMES = 14
ENROLL_CAPTURES = 24
ENROLL_PROMPTS = [
    "Look straight at the camera",
    "Turn your head slightly left",
    "Turn your head slightly right",
    "Tilt your head slightly up",
    "Tilt your head slightly down",
    "Look straight — hold still",
]

DEFAULT_CONFIG_DIR = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "FaceDrop"
)
DEFAULT_PENDING_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "FaceDrop", "pending"
)


# -------------------- PBKDF2 password fallback --------------------
def hash_password(password: str, iterations: int = 120_000) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    if not password or not stored:
        return False
    try:
        algo, iters_s, salt_b64, dk_b64 = stored.split("$", 3)
        if algo != "pbkdf2":
            return False
        iters = int(iters_s)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


# -------------------- UnlockScanner (14-frame rule) --------------------
class UnlockScanner:
    """
    Requires the SAME enrolled person to be matched for `required_frames`
    (default 14) consecutive frames before marking verified.
    - Unknown face or no face resets progress to 0.
    - Switching to a different enrolled person restarts the count at 1.
    """

    def __init__(self, required_frames: int = REQUIRED_FRAMES):
        self.required_frames = max(1, int(required_frames))
        self.current_name = None
        self.count = 0
        self.verified = False

    def reset(self):
        self.current_name = None
        self.count = 0
        self.verified = False

    @property
    def progress(self) -> float:
        return min(1.0, self.count / float(self.required_frames))

    def update(self, matched_name):
        """
        Feed one frame's recognition result.
        Pass the enrolled person's name string, or None for no face / unknown.
        Returns dict: {state, name, count, progress, verified}.
        """
        if not matched_name:
            self.reset()
            return {"state": "scanning", "name": None, "count": 0, "progress": 0.0, "verified": False}

        if matched_name == self.current_name:
            self.count += 1
        else:
            self.current_name = matched_name
            self.count = 1
            self.verified = False

        if self.count >= self.required_frames:
            self.verified = True
            return {
                "state": "verified",
                "name": self.current_name,
                "count": self.count,
                "progress": 1.0,
                "verified": True,
            }
        return {
            "state": "scanning",
            "name": self.current_name,
            "count": self.count,
            "progress": self.progress,
            "verified": False,
        }


# -------------------- Enrolled people & settings store --------------------
class FaceStore:
    def __init__(self, config_dir: str = DEFAULT_CONFIG_DIR):
        self.config_dir = config_dir
        self.meta_path = os.path.join(config_dir, "faceid.json")
        self.faces_dir = os.path.join(config_dir, "faces")
        self.people = []                  # list of {"name": str, "samples": int}
        self.strictness = 58.0            # lower = stricter (LBPH distance threshold)
        self.password_hash = ""
        self.require_face_approval = True
        self.approval_timeout = 60
        self.camera_index = 0
        self.load()

    def load(self):
        try:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.people = list(d.get("people", []))
            self.strictness = float(d.get("strictness", 58.0))
            self.password_hash = str(d.get("password_hash", ""))
            self.require_face_approval = bool(d.get("require_face_approval", True))
            self.approval_timeout = max(10, int(d.get("approval_timeout", 60)))
            self.camera_index = int(d.get("camera_index", 0))
        except Exception:
            pass

    def save(self):
        os.makedirs(self.config_dir, exist_ok=True)
        with open(self.meta_path, "w", encoding="utf-8") as f:
            json.dump({
                "people": self.people,
                "strictness": self.strictness,
                "password_hash": self.password_hash,
                "require_face_approval": self.require_face_approval,
                "approval_timeout": self.approval_timeout,
                "camera_index": self.camera_index,
            }, f, indent=2)

    @property
    def has_enrolled_faces(self) -> bool:
        return len(self.people) > 0

    def add_person(self, name: str, samples: int = ENROLL_CAPTURES):
        name = (name or "").strip()
        if not name:
            return
        self.people = [p for p in self.people if p["name"] != name]
        self.people.append({"name": name, "samples": int(samples)})
        self.save()

    def remove_person(self, name: str):
        self.people = [p for p in self.people if p["name"] != name]
        pdir = os.path.join(self.faces_dir, name)
        if os.path.isdir(pdir):
            shutil.rmtree(pdir, ignore_errors=True)
        self.save()

    def set_password(self, password: str):
        self.password_hash = hash_password(password) if password else ""
        self.save()

    def check_password(self, password: str) -> bool:
        return verify_password(password, self.password_hash)


# -------------------- Pending / quarantine manager --------------------
class PendingManager:
    """
    Holds incoming files in quarantine (%LOCALAPPDATA%\\FaceDrop\\pending\\<tid>\\)
    until the user approves by face scan (or FaceID password) or rejects/times out.
    """

    def __init__(self, pending_dir: str = DEFAULT_PENDING_DIR, save_dir: str = ""):
        self.pending_dir = pending_dir
        self.save_dir = save_dir or os.path.join(os.path.expanduser("~"), "Downloads", "FaceDrop")

    def stage_path(self, transfer_id: str, filename: str) -> str:
        tdir = os.path.join(self.pending_dir, transfer_id)
        os.makedirs(tdir, exist_ok=True)
        return os.path.join(tdir, os.path.basename(filename) or "file")

    def approve(self, transfer_id: str, filename: str) -> str:
        """Move staged file from pending into Downloads\\FaceDrop and return final path."""
        src = os.path.join(self.pending_dir, transfer_id, os.path.basename(filename) or "file")
        if not os.path.exists(src):
            raise FileNotFoundError(f"Pending file not found: {src}")
        os.makedirs(self.save_dir, exist_ok=True)
        dest = os.path.join(self.save_dir, os.path.basename(filename) or "file")
        base, ext = os.path.splitext(dest)
        n = 1
        while os.path.exists(dest):
            dest = f"{base} ({n}){ext}"
            n += 1
        shutil.move(src, dest)
        shutil.rmtree(os.path.join(self.pending_dir, transfer_id), ignore_errors=True)
        return dest

    def discard(self, transfer_id: str):
        """Delete the quarantined transfer (on reject or expiration)."""
        tdir = os.path.join(self.pending_dir, transfer_id)
        if os.path.isdir(tdir):
            shutil.rmtree(tdir, ignore_errors=True)

    def exists(self, transfer_id: str, filename: str) -> bool:
        return os.path.exists(
            os.path.join(self.pending_dir, transfer_id, os.path.basename(filename) or "file")
        )


# -------------------- Optional OpenCV Haar + LBPH engine --------------------
class FaceEngine:
    """Thin Haar cascade + LBPH recognizer wrapper."""

    def __init__(self, store: FaceStore):
        self.store = store
        self.detector = None
        self.recognizer = None
        self.labels = {}  # id -> name
        if HAS_CV2:
            try:
                cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
                self.detector = cv2.CascadeClassifier(cascade_path)
                self.train()
            except Exception:
                self.detector = None

    def train(self):
        if not HAS_CV2 or not os.path.isdir(self.store.faces_dir):
            return False
        faces, ids = [], []
        self.labels = {}
        cur_id = 0
        for p in self.store.people:
            name = p["name"]
            pdir = os.path.join(self.store.faces_dir, name)
            if not os.path.isdir(pdir):
                continue
            self.labels[cur_id] = name
            for fn in os.listdir(pdir):
                if fn.lower().endswith(".png"):
                    img = cv2.imread(os.path.join(pdir, fn), cv2.IMREAD_GRAYSCALE)
                    if img is not None:
                        faces.append(img)
                        ids.append(cur_id)
            cur_id += 1
        if not faces:
            self.recognizer = None
            return False
        self.recognizer = cv2.face.LBPHFaceRecognizer_create()
        self.recognizer.train(faces, np.array(ids))
        return True

    def detect_and_recognize(self, gray_frame):
        """Return list of (x, y, w, h, name_or_None, confidence)."""
        if not HAS_CV2 or self.detector is None:
            return []
        rects = self.detector.detectMultiScale(gray_frame, scaleFactor=1.15, minNeighbors=5, minSize=(80, 80))
        out = []
        for (x, y, w, h) in rects:
            roi = cv2.resize(gray_frame[y:y + h, x:x + w], (200, 200))
            name, conf = None, 999.0
            if self.recognizer is not None:
                label_id, conf = self.recognizer.predict(roi)
                if conf <= self.store.strictness:
                    name = self.labels.get(label_id)
            out.append((x, y, w, h, name, float(conf)))
        return out
