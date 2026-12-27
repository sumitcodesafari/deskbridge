"""Small system notices when a computer connects or goes away."""
import ctypes
import logging
import subprocess
import sys
import threading
import time

log = logging.getLogger("deskbridge.notify")


class Notices:
    """A drop that heals within `delay` seconds is not worth mentioning."""

    def __init__(self, config, show=None, delay=5.0):
        self.config, self.delay = config, delay
        self.show = show or system_notice
        self._online = set()
        self._timers = {}
        self._lock = threading.Lock()

    def connected(self, peer_id, name):
        with self._lock:
            timer = self._timers.pop(peer_id, None)
            if timer:
                timer.cancel()
            fresh = peer_id not in self._online
            self._online.add(peer_id)
        if fresh:
            self._say(f"{name} connected")

    def disconnected(self, peer_id, name):
        def later():
            with self._lock:
                if self._timers.get(peer_id) is not timer:
                    return
                del self._timers[peer_id]
                self._online.discard(peer_id)
            self._say(f"{name} disconnected")

        timer = threading.Timer(self.delay, later)
        timer.daemon = True
        with self._lock:
            self._timers[peer_id] = timer
        timer.start()

    def warn(self, text):
        self._say(text)

    def _say(self, text):
        if self.config["notifications"]:
            try:
                self.show(text)
            except Exception:
                log.exception("could not show a notice")


def system_notice(text):
    if sys.platform == "darwin":
        # The text is passed as an argument, never as part of the script.
        subprocess.Popen(["/usr/bin/osascript", "-e", "on run argv",
                          "-e", 'display notification (item 1 of argv) with title "DeskBridge"',
                          "-e", "end run", text])
    elif sys.platform == "win32":
        threading.Thread(target=_windows_balloon, args=(text,), daemon=True).start()


def _windows_balloon(text):
    from ctypes import wintypes as w

    class Data(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT),
                    ("uFlags", w.UINT), ("uCallbackMessage", w.UINT), ("hIcon", w.HICON),
                    ("szTip", w.WCHAR * 128), ("dwState", w.DWORD), ("dwStateMask", w.DWORD),
                    ("szInfo", w.WCHAR * 256), ("uVersion", w.UINT),
                    ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                    ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]

    user32, shell32 = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32")
    user32.CreateWindowExW.restype = w.HWND
    user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + \
        [ctypes.c_int] * 4 + [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    user32.LoadIconW.restype = w.HICON
    user32.LoadIconW.argtypes = [w.HINSTANCE, ctypes.c_void_p]
    user32.DestroyWindow.argtypes = [w.HWND]
    shell32.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(Data)]

    window = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    data = Data(cbSize=ctypes.sizeof(Data), hWnd=window, uID=1,
                uFlags=0x2 | 0x4 | 0x10,            # icon, tip, balloon
                hIcon=user32.LoadIconW(None, 32512), szTip="DeskBridge",
                szInfo=text[:255], szInfoTitle="DeskBridge", dwInfoFlags=1)
    shell32.Shell_NotifyIconW(0, ctypes.byref(data))    # add
    time.sleep(6)
    shell32.Shell_NotifyIconW(2, ctypes.byref(data))    # remove
    user32.DestroyWindow(window)
