"""Windows input capture, injection and clipboard, using only the Win32 API."""
import ctypes
import io
import logging
import threading
import time
from ctypes import wintypes as w

from PIL import Image

from .. import clip as rules, keys

log = logging.getLogger("deskbridge.windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)
MONITORPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
OUR_TAG = 0x44425247          # marks events we inject, so we ignore them

WM_KEYDOWN, WM_SYSKEYDOWN, WM_QUIT = 0x100, 0x104, 0x12
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x200, 0x20A, 0x20E
BUTTON_MESSAGES = {0x201: ("left", True), 0x202: ("left", False),
                   0x204: ("right", True), 0x205: ("right", False),
                   0x207: ("middle", True), 0x208: ("middle", False)}
BUTTON_FLAGS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40),
                "x1": (0x80, 0x100), "x2": (0x80, 0x100)}
CF_UNICODETEXT, CF_DIB, CF_HDROP = 13, 8, 15


class KBDLL(ctypes.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ULONG_PTR)]


class MSLL(ctypes.Structure):
    _fields_ = [("pt", w.POINT), ("mouseData", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
                ("dwFlags", w.DWORD), ("time", w.DWORD), ("extra", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("extra", ULONG_PTR)]


class _UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _UNION)]


def _declare(library, name, result, *args):
    function = getattr(library, name)
    function.restype, function.argtypes = result, args


_declare(user32, "SetWindowsHookExW", w.HHOOK, ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD)
_declare(user32, "CallNextHookEx", LRESULT, w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM)
_declare(user32, "UnhookWindowsHookEx", w.BOOL, w.HHOOK)
_declare(user32, "GetMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
_declare(user32, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
_declare(user32, "SendInput", w.UINT, w.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_declare(user32, "SetCursorPos", w.BOOL, ctypes.c_int, ctypes.c_int)
_declare(user32, "GetCursorPos", w.BOOL, ctypes.POINTER(w.POINT))
_declare(user32, "EnumDisplayMonitors", w.BOOL, w.HDC, ctypes.c_void_p, MONITORPROC, w.LPARAM)
_declare(user32, "OpenClipboard", w.BOOL, w.HWND)
_declare(user32, "CloseClipboard", w.BOOL)
_declare(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
         ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
         w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
_declare(user32, "DestroyWindow", w.BOOL, w.HWND)
_declare(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
_declare(user32, "EmptyClipboard", w.BOOL)
_declare(user32, "GetClipboardData", w.HANDLE, w.UINT)
_declare(user32, "SetClipboardData", w.HANDLE, w.UINT, w.HANDLE)
_declare(user32, "GetClipboardSequenceNumber", w.DWORD)
_declare(user32, "RegisterClipboardFormatW", w.UINT, w.LPCWSTR)
_declare(kernel32, "SetThreadExecutionState", w.DWORD, w.DWORD)
_declare(kernel32, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
_declare(kernel32, "GlobalAlloc", w.HGLOBAL, w.UINT, ctypes.c_size_t)
_declare(kernel32, "GlobalLock", ctypes.c_void_p, w.HGLOBAL)
_declare(kernel32, "GlobalUnlock", w.BOOL, w.HGLOBAL)
_declare(kernel32, "GlobalSize", ctypes.c_size_t, w.HGLOBAL)


def _physical_pixels():
    """Make this thread see real pixels, even with different scaling per screen."""
    function = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if function:
        function.argtypes, function.restype = [ctypes.c_void_p], ctypes.c_void_p
        function(ctypes.c_void_p(-4))


class Windows:
    os_name = "windows"

    def __init__(self):
        try:    # real pixel coordinates on scaled displays
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            user32.SetProcessDPIAware()
        self._engine = None
        self._awake = False
        self._grabbed = False
        self._park = (0, 0)
        self._grabbed_at = 0.0
        self._monitors = []
        self._monitors_at = 0.0
        self._clip_seq = None
        self._clip = None
        self._png = user32.RegisterClipboardFormatW("PNG")
        self._thread_id = None
        self._ready = threading.Event()

    def warning(self):
        return ""

    def mouse_held(self):
        return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4, 5, 6))

    def keep_awake(self, on):
        # Always called from the same thread, which Windows requires for this.
        if on != self._awake:
            self._awake = on
            # ES_CONTINUOUS, plus ES_SYSTEM_REQUIRED while wanted
            kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))

    def wake_display(self):
        kernel32.SetThreadExecutionState(0x00000002)    # ES_DISPLAY_REQUIRED
        self._mouse(0x0001)                             # a zero-distance move

    def monitors(self):
        _physical_pixels()
        if time.monotonic() - self._monitors_at > 2:
            found = []

            def add(handle, dc, rect, data):
                r = rect.contents
                found.append([r.left, r.top, r.right - r.left, r.bottom - r.top])
                return 1

            user32.EnumDisplayMonitors(None, None, MONITORPROC(add), 0)
            self._monitors = found or self._monitors or [[0, 0, 1920, 1080]]
            self._monitors_at = time.monotonic()
        return self._monitors

    # -- capture -----------------------------------------------------------
    def start(self, engine):
        self._engine = engine
        threading.Thread(target=self._hooks, daemon=True).start()
        self._ready.wait(3)

    def stop(self):
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _hooks(self):
        _physical_pixels()
        self._thread_id = kernel32.GetCurrentThreadId()
        self._keyboard_proc = HOOKPROC(self._on_keyboard)
        self._mouse_proc = HOOKPROC(self._on_mouse)
        module = kernel32.GetModuleHandleW(None)
        hooks = [user32.SetWindowsHookExW(13, self._keyboard_proc, module, 0),
                 user32.SetWindowsHookExW(14, self._mouse_proc, module, 0)]
        if not all(hooks):
            log.error("could not install input hooks: %s", ctypes.get_last_error())
        self._ready.set()
        message = w.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            pass
        for hook in hooks:
            if hook:
                user32.UnhookWindowsHookEx(hook)

    def _on_keyboard(self, code, wparam, lparam):
        try:
            if code == 0:
                event = ctypes.cast(lparam, ctypes.POINTER(KBDLL)).contents
                if event.extra != OUR_TAG:
                    extended = bool(event.flags & 0x01)
                    scan = event.scanCode
                    if event.vkCode == 0x13:        # Pause
                        scan, extended = 69, False
                    elif event.vkCode == 0x90:      # Num Lock
                        scan, extended = 69, True
                    hid = keys.WINDOWS.get((scan, extended))
                    down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    if hid is not None and self._engine.on_key(hid, down):
                        return 1
        except Exception:
            log.exception("keyboard hook")
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _on_mouse(self, code, wparam, lparam):
        try:
            if code == 0:
                event = ctypes.cast(lparam, ctypes.POINTER(MSLL)).contents
                if event.extra != OUR_TAG and self._handle_mouse(wparam, event):
                    return 1
        except Exception:
            log.exception("mouse hook")
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle_mouse(self, message, event):
        engine = self._engine
        if message == WM_MOUSEMOVE:
            x, y = event.pt.x, event.pt.y
            now = w.POINT()
            user32.GetCursorPos(ctypes.byref(now))
            dx, dy = x - now.x, y - now.y
            if self._grabbed:
                # Events made just before the pointer was parked would jump.
                fresh = time.monotonic() - self._grabbed_at < 0.1
                if (fresh and abs(dx) + abs(dy) > 300) or not (dx or dy):
                    return True
            else:
                rect = self._rect_at(now.x, now.y)
                # A point outside the screen is a push, whatever the last position says.
                if x < rect[0]:
                    dx = min(dx, -1)
                elif x >= rect[0] + rect[2]:
                    dx = max(dx, 1)
                if y < rect[1]:
                    dy = min(dy, -1)
                elif y >= rect[1] + rect[3]:
                    dy = max(dy, 1)
                x = min(max(x, rect[0]), rect[0] + rect[2] - 1)
                y = min(max(y, rect[1]), rect[1] + rect[3] - 1)
            return bool(dx or dy) and engine.on_move(x, y, dx, dy)
        if message in BUTTON_MESSAGES:
            return engine.on_button(*BUTTON_MESSAGES[message])
        if message in (0x20B, 0x20C):
            which = "x1" if (event.mouseData >> 16) == 1 else "x2"
            return engine.on_button(which, message == 0x20B)
        if message in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            delta = ctypes.c_short(event.mouseData >> 16).value / 120
            if message == WM_MOUSEWHEEL:
                return engine.on_wheel(0, delta)
            return engine.on_wheel(delta, 0)
        return False

    def _rect_at(self, x, y):
        for rect in self.monitors():
            if rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]:
                return rect
        return self.monitors()[0]

    def grab(self):
        """Park the pointer in the middle of the main screen while we are away."""
        rect = self._rect_at(0, 0)
        self._park = (rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
        self._grabbed = True
        self._grabbed_at = time.monotonic()
        user32.SetCursorPos(*self._park)

    def release(self, at=None):
        _physical_pixels()
        self._grabbed = False
        user32.SetCursorPos(*(at or self._park))

    # -- injection ---------------------------------------------------------
    def _send(self, item):
        user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))

    def _mouse(self, flags, data=0, dx=0, dy=0):
        item = INPUT(type=0)
        item.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
        self._send(item)

    def move_cursor(self, x, y, buttons=()):
        _physical_pixels()
        left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        ax = int((x - left) * 65535 / max(width - 1, 1))
        ay = int((y - top) * 65535 / max(height - 1, 1))
        self._mouse(0x0001 | 0x8000 | 0x4000, dx=ax, dy=ay)

    def key(self, hid, down):
        code = keys.WINDOWS_REVERSE.get(hid)
        if code is None:
            return
        scan, extended = code
        flags = 0x0008 | (0x0001 if extended else 0) | (0 if down else 0x0002)
        item = INPUT(type=1)
        item.u.ki = KEYBDINPUT(0, scan, flags, 0, OUR_TAG)
        if hid == 0x48:     # Pause has no usable scan code
            item.u.ki = KEYBDINPUT(0x13, 0, 0 if down else 0x0002, 0, OUR_TAG)
        self._send(item)

    def button(self, button, down):
        flags = BUTTON_FLAGS[button][0 if down else 1]
        self._mouse(flags, {"x1": 1, "x2": 2}.get(button, 0))

    def wheel(self, dx, dy):
        if dy:
            self._mouse(0x0800, int(dy * 120))
        if dx:
            self._mouse(0x1000, int(dx * 120))

    # -- clipboard ---------------------------------------------------------
    def _open_clipboard(self, owner=None):
        for _ in range(10):
            if user32.OpenClipboard(owner):
                return True
            time.sleep(0.02)
        return False

    def _read(self, fmt):
        handle = user32.GetClipboardData(fmt)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.string_at(pointer, kernel32.GlobalSize(handle))
        finally:
            kernel32.GlobalUnlock(handle)

    def _write(self, fmt, data):
        handle = kernel32.GlobalAlloc(0x0002, len(data))
        pointer = kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(fmt, handle)

    def get_clipboard(self):
        sequence = user32.GetClipboardSequenceNumber()
        if sequence == self._clip_seq:
            return self._clip
        if not self._open_clipboard():
            return None
        try:
            files = self._copied_files()
            text = self._read(CF_UNICODETEXT)
            png = None if text else self._read(self._png)
            dib = None if text or png else self._read(CF_DIB)
        finally:
            user32.CloseClipboard()
        clip = None
        if len(files) == 1 and rules.is_image_file(files[0]):     # copied in Explorer
            try:
                out = io.BytesIO()
                Image.open(files[0]).save(out, "PNG")
                clip = ("image", out.getvalue())
            except Exception:
                log.exception("could not read the copied picture")
        if clip:
            pass
        elif text:
            clean = text.decode("utf-16-le", "ignore").split("\0")[0].replace("\r\n", "\n")
            clip = ("text", clean.encode("utf-8"))
        elif png:
            clip = ("image", png)
        elif dib:
            try:
                clip = ("image", _dib_to_png(dib))
            except Exception:
                log.exception("could not read the copied image")
        self._clip_seq, self._clip = sequence, clip
        return clip

    def _copied_files(self):
        handle = user32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        query = ctypes.windll.shell32.DragQueryFileW
        query.argtypes = [w.HANDLE, w.UINT, w.LPWSTR, w.UINT]
        query.restype = w.UINT
        paths = []
        for index in range(query(handle, 0xFFFFFFFF, None, 0)):
            buffer = ctypes.create_unicode_buffer(query(handle, index, None, 0) + 1)
            query(handle, index, buffer, len(buffer))
            paths.append(buffer.value)
        return paths

    def set_clipboard(self, kind, data):
        # Windows needs an owner window before it accepts clipboard data.
        owner = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0,
                                       None, None, None, None)
        if not self._open_clipboard(owner):
            user32.DestroyWindow(owner)
            return
        try:
            user32.EmptyClipboard()
            if kind == "text":
                text = data.decode("utf-8", "ignore").replace("\n", "\r\n")
                self._write(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))
            else:
                out = io.BytesIO()
                Image.open(io.BytesIO(data)).convert("RGB").save(out, "BMP")
                self._write(CF_DIB, out.getvalue()[14:])
                self._write(self._png, data)
        finally:
            user32.CloseClipboard()
            user32.DestroyWindow(owner)


def _dib_to_png(dib):
    header = int.from_bytes(dib[:4], "little")
    bits = int.from_bytes(dib[14:16], "little")
    compression = int.from_bytes(dib[16:20], "little")
    colors = int.from_bytes(dib[32:36], "little") or (1 << bits if bits <= 8 else 0)
    offset = 14 + header + colors * 4 + (12 if compression == 3 and header == 40 else 0)
    bmp = b"BM" + (14 + len(dib)).to_bytes(4, "little") + bytes(4) + offset.to_bytes(4, "little")
    out = io.BytesIO()
    Image.open(io.BytesIO(bmp + dib)).save(out, "PNG")
    return out.getvalue()
