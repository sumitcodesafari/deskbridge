"""Start with the computer: a per-user entry, so no admin rights are needed."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path

NAME = "DeskBridge"


def command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--background"]
    script = Path(__file__).resolve().parent.parent / "run.py"
    python = sys.executable
    if sys.platform == "win32":
        python = python.replace("python.exe", "pythonw.exe")
    return [python, str(script), "--background"]


def _plist():
    return Path.home() / "Library" / "LaunchAgents" / "com.deskbridge.app.plist"


def supported():
    return sys.platform in ("win32", "darwin")


def enabled():
    if sys.platform == "darwin":
        return _plist().exists()
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
                winreg.QueryValueEx(key, NAME)
            return True
        except OSError:
            return False
    return False


_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_enabled(value):
    if sys.platform == "darwin":
        path = _plist()
        if value:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps({
                "Label": "com.deskbridge.app", "ProgramArguments": command(),
                "RunAtLoad": True,
                # Restart after a crash, but not after the user presses Quit.
                "KeepAlive": {"SuccessfulExit": False},
            }))
        elif path.exists():
            path.unlink()
    elif sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as key:
            if value:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ,
                                  subprocess.list2cmdline(command()))
            else:
                try:
                    winreg.DeleteValue(key, NAME)
                except FileNotFoundError:
                    pass
