"""Settings saved in the user's own profile (never inside the repository)."""
import json
import os
import secrets
import socket
import sys
import threading
import uuid
from pathlib import Path

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def config_dir():
    override = os.environ.get("DESKBRIDGE_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "DeskBridge"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "DeskBridge"
    return Path.home() / ".config" / "deskbridge"


def new_pairing_code():
    chars = "".join(secrets.choice(ALPHABET) for _ in range(16))
    return "-".join(chars[i:i + 4] for i in range(0, 16, 4))


def normalize_code(code):
    return "".join(ch for ch in code.upper() if ch.isalnum())


def defaults():
    return {
        "node_id": uuid.uuid4().hex,
        "name": socket.gethostname().split(".")[0] or "computer",
        "pairing_code": new_pairing_code(),
        "port": 24870,
        "manual_hosts": [],
        "last_hosts": {},
        "share_clipboard": True,
        "swap_cmd_ctrl": True,
        "notifications": True,
        "keep_awake": True,
        "auto_update": True,
        "layout": {"version": 0, "positions": {}, "names": {}},
    }


class Config:
    def __init__(self, directory=None):
        self.path = Path(directory or config_dir()) / "config.json"
        self.data = defaults()
        self._lock = threading.Lock()
        try:
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        self.save()

    def save(self):
        with self._lock:
            self._write()

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        try:
            os.chmod(temp, 0o600)  # holds the pairing code
        except OSError:
            pass
        os.replace(temp, self.path)

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value
        self.save()
