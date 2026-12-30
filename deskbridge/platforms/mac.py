"""macOS input capture, injection and clipboard through Quartz and AppKit."""
import ctypes
import io
import logging
import os
import subprocess
import threading
import time
from pathlib import Path

import AppKit
import objc
import Quartz as Q
from Foundation import NSData, NSProcessInfo, NSURL
from PIL import Image

from .. import clip as rules, keys

log = logging.getLogger("deskbridge.mac")

OUR_TAG = 0x44425247
MOVES = (Q.kCGEventMouseMoved, Q.kCGEventLeftMouseDragged,
         Q.kCGEventRightMouseDragged, Q.kCGEventOtherMouseDragged)
DOWNS = (Q.kCGEventLeftMouseDown, Q.kCGEventRightMouseDown, Q.kCGEventOtherMouseDown)
UPS = (Q.kCGEventLeftMouseUp, Q.kCGEventRightMouseUp, Q.kCGEventOtherMouseUp)
BUTTON_NUMBERS = {"left": 0, "right": 1, "middle": 2, "x1": 3, "x2": 4}
BUTTON_NAMES = {number: name for name, number in BUTTON_NUMBERS.items()}
# Bit set in the event flags while each physical modifier is held.
MODIFIER_BITS = {59: 0x1, 56: 0x2, 60: 0x4, 55: 0x8, 54: 0x10, 58: 0x20, 61: 0x40, 62: 0x2000}
MODIFIER_FLAGS = {
    keys.LCTRL: (Q.kCGEventFlagMaskControl, 0x1),
    keys.RCTRL: (Q.kCGEventFlagMaskControl, 0x2000),
    keys.LSHIFT: (Q.kCGEventFlagMaskShift, 0x2),
    keys.RSHIFT: (Q.kCGEventFlagMaskShift, 0x4),
    keys.LALT: (Q.kCGEventFlagMaskAlternate, 0x20),
    keys.RALT: (Q.kCGEventFlagMaskAlternate, 0x40),
    keys.LGUI: (Q.kCGEventFlagMaskCommand, 0x8),
    keys.RGUI: (Q.kCGEventFlagMaskCommand, 0x10),
}


class Mac:
    os_name = "mac"

    def __init__(self):
        self._engine = None
        self._awake = None          # the running 'caffeinate' helper
        self._woke_at = 0.0
        self._loop = None
        self._tap = None
        self._grabbed = False
        self._modifiers = set()
        self._monitors = []
        self._monitors_at = 0.0
        self._clicks = (0.0, None, (0, 0), 0)   # time, button, point, count
        self._clip_count = None
        self._clip = None
        self._last_pos = None
        self._source = Q.CGEventSourceCreate(Q.kCGEventSourceStateHIDSystemState)
        try:
            Q.CGEventSourceSetLocalEventsSuppressionInterval(self._source, 0.0)
        except Exception:
            pass

    def warning(self):
        try:
            from ApplicationServices import AXIsProcessTrusted
            trusted = AXIsProcessTrusted()
        except Exception:
            trusted = True
        if self._tap is None or not trusted:
            return ("Allow DeskBridge in System Settings > Privacy & Security > "
                    "Accessibility and Input Monitoring. It connects by itself after that.")
        return ""

    def mouse_held(self):
        state = Q.kCGEventSourceStateCombinedSessionState
        return any(Q.CGEventSourceButtonState(state, n) for n in range(5))

    def keep_awake(self, on):
        running = self._awake is not None and self._awake.poll() is None
        if on and not running:
            # -i: no idle sleep. -w: the helper ends if DeskBridge ends.
            self._awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
        elif not on and running:
            self._awake.terminate()
            self._awake = None

    def wake_display(self):
        if time.monotonic() - self._woke_at > 2:
            self._woke_at = time.monotonic()
            # -u tells macOS the user is active, which turns the screen on.
            subprocess.Popen(["/usr/bin/caffeinate", "-u", "-t", "5"])

    def monitors(self):
        if time.monotonic() - self._monitors_at > 2:
            _, ids, count = Q.CGGetActiveDisplayList(16, None, None)
            found = []
            for display in ids[:count]:
                b = Q.CGDisplayBounds(display)
                found.append([int(b.origin.x), int(b.origin.y),
                              int(b.size.width), int(b.size.height)])
            self._monitors = found or self._monitors or [[0, 0, 1440, 900]]
            self._monitors_at = time.monotonic()
        return self._monitors

    def run_main(self, done, open_settings):
        """Run the app's main loop, so opening the app again shows the settings."""
        class Delegate(AppKit.NSObject):
            def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
                open_settings()
                return False

        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        delegate = Delegate.alloc().init()
        app.setDelegate_(delegate)
        app.finishLaunching()
        while not done.is_set():
            with objc.autorelease_pool():
                event = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    AppKit.NSEventMaskAny,
                    AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.3),
                    AppKit.NSDefaultRunLoopMode, True)
                if event:
                    app.sendEvent_(event)

    # -- capture -----------------------------------------------------------
    def start(self, engine):
        self._engine = engine
        # Stop macOS "App Nap" from slowing down this background app.
        # 0x00EFFFFF: user initiated, may still idle-sleep. 0xFF00000000: low latency.
        self._activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            0x00EFFFFF | 0xFF00000000, "Sharing keyboard and mouse")
        try:    # show the permission prompt the first time
            from ApplicationServices import (AXIsProcessTrustedWithOptions,
                                             kAXTrustedCheckOptionPrompt)
            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
            Q.CGRequestListenEventAccess()
        except Exception:
            log.exception("permission prompt")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.keep_awake(False)
        if self._loop:
            Q.CFRunLoopStop(self._loop)

    def _run(self):
        _boost_thread_qos()
        mask = 0
        for kind in MOVES + DOWNS + UPS + (Q.kCGEventKeyDown, Q.kCGEventKeyUp,
                                           Q.kCGEventFlagsChanged, Q.kCGEventScrollWheel):
            mask |= Q.CGEventMaskBit(kind)
        while True:     # wait until the user grants permission
            tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap,
                                     Q.kCGEventTapOptionDefault, mask, self._on_event, None)
            if tap:
                break
            time.sleep(2)
        self._tap = tap
        self._loop = Q.CFRunLoopGetCurrent()
        source = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
        Q.CFRunLoopAddSource(self._loop, source, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        Q.CFRunLoopRun()

    def _on_event(self, proxy, kind, event, refcon):
        try:
            with objc.autorelease_pool():
                # macOS switches a slow tap off (often after sleep). Switch it back on.
                if kind in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                    Q.CGEventTapEnable(self._tap, True)
                    return event
                if Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == OUR_TAG:
                    return event
                if self._handle(kind, event):
                    return None
        except Exception:
            log.exception("event tap")
        return event

    def _handle(self, kind, event):
        engine = self._engine
        value = lambda field: Q.CGEventGetIntegerValueField(event, field)
        if kind in MOVES:
            point = Q.CGEventGetLocation(event)
            dx, dy = value(Q.kCGMouseEventDeltaX), value(Q.kCGMouseEventDeltaY)
            return engine.on_move(int(point.x), int(point.y), dx, dy)
        if kind in DOWNS or kind in UPS:
            name = BUTTON_NAMES.get(value(Q.kCGMouseEventButtonNumber))
            return bool(name) and engine.on_button(name, kind in DOWNS)
        if kind == Q.kCGEventScrollWheel:
            dy = value(Q.kCGScrollWheelEventPointDeltaAxis1) / 40
            dx = value(Q.kCGScrollWheelEventPointDeltaAxis2) / 40
            return engine.on_wheel(-dx, dy)
        code = value(Q.kCGKeyboardEventKeycode)
        hid = keys.MAC.get(code)
        if hid is None:
            return False
        if kind == Q.kCGEventFlagsChanged:
            if code == 57:      # Caps Lock reports only a change of state
                pressed = engine.on_key(hid, True)
                engine.on_key(hid, False)
                return pressed
            down = bool(Q.CGEventGetFlags(event) & MODIFIER_BITS.get(code, 0))
            return engine.on_key(hid, down)
        return engine.on_key(hid, kind == Q.kCGEventKeyDown)

    def grab(self):
        """Freeze and hide the pointer while we are away."""
        self._grabbed = True
        Q.CGAssociateMouseAndMouseCursorPosition(False)
        Q.CGDisplayHideCursor(Q.CGMainDisplayID())

    def release(self, at=None):
        if at:
            Q.CGWarpMouseCursorPosition(at)
        self._last_pos = at
        Q.CGAssociateMouseAndMouseCursorPosition(True)
        if self._grabbed:
            Q.CGDisplayShowCursor(Q.CGMainDisplayID())
        self._grabbed = False

    # -- injection ---------------------------------------------------------
    def _post(self, event):
        flags = 0
        for hid in self._modifiers:
            general, device = MODIFIER_FLAGS[hid]
            flags |= general | device
        Q.CGEventSetFlags(event, flags)
        Q.CGEventSetIntegerValueField(event, Q.kCGEventSourceUserData, OUR_TAG)
        Q.CGEventPost(Q.kCGHIDEventTap, event)

    def _position(self):
        point = Q.CGEventGetLocation(Q.CGEventCreate(None))
        return (point.x, point.y)

    def move_cursor(self, x, y, buttons=()):
        if "left" in buttons:
            kind, button = Q.kCGEventLeftMouseDragged, 0
        elif "right" in buttons:
            kind, button = Q.kCGEventRightMouseDragged, 1
        elif buttons:
            kind, button = Q.kCGEventOtherMouseDragged, 2
        else:
            kind, button = Q.kCGEventMouseMoved, 0
        with objc.autorelease_pool():
            old = self._last_pos if self._last_pos is not None else self._position()
            self._last_pos = (x, y)
            event = Q.CGEventCreateMouseEvent(self._source, kind, (x, y), button)
            Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaX, int(x - old[0]))
            Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaY, int(y - old[1]))
            self._post(event)

    def button(self, button, down):
        number = BUTTON_NUMBERS[button]
        kinds = DOWNS if down else UPS
        kind = kinds[min(number, 2)]
        point = self._position()
        when, last, where, count = self._clicks
        if down:    # macOS needs the click count to recognise double clicks
            near = abs(point[0] - where[0]) < 5 and abs(point[1] - where[1]) < 5
            count = count + 1 if button == last and near and time.monotonic() - when < 0.5 else 1
            self._clicks = (time.monotonic(), button, point, count)
        event = Q.CGEventCreateMouseEvent(self._source, kind, point, number)
        Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, count or 1)
        self._post(event)

    def wheel(self, dx, dy):
        event = Q.CGEventCreateScrollWheelEvent(
            self._source, Q.kCGScrollEventUnitPixel, 2, int(dy * 40), int(-dx * 40))
        self._post(event)

    def key(self, hid, down):
        code = keys.MAC_REVERSE.get(hid)
        if code is None:
            return
        if hid in MODIFIER_FLAGS:
            (self._modifiers.add if down else self._modifiers.discard)(hid)
        self._post(Q.CGEventCreateKeyboardEvent(self._source, code, down))

    # -- clipboard ---------------------------------------------------------
    def get_clipboard(self):
        with objc.autorelease_pool():
            return self._read_clipboard()

    def _read_clipboard(self):
        board = AppKit.NSPasteboard.generalPasteboard()
        count = board.changeCount()
        if count == self._clip_count:
            return self._clip
        clip = None
        files = self._copied_files(board)
        if not files and board.stringForType_(AppKit.NSPasteboardTypeFileURL):
            log.warning("a file was copied but its location could not be read")
        text = board.stringForType_(AppKit.NSPasteboardTypeString)
        picture = len(files) == 1 and Path(files[0]).suffix.lower() in rules.IMAGE_TYPES
        if files:
            log.info("copied %d file(s): %s", len(files), ", ".join(files)[:400])
        if picture:
            # Finder also offers the file name as text and its icon as a picture.
            reason = rules.problem(files[0])
            png = None if reason else _file_to_png(files[0])
            if png:
                log.info("sending the picture (%d KB)", len(png) // 1024)
                clip = ("image", png)
            else:
                reason = reason or "macOS could not decode it"
                log.warning("cannot send %s: %s", files[0], reason)
                if self._engine:
                    self._engine.notices.warn(f"Could not send the picture: {reason}")
                # Sending just the file name would only be confusing.
                self._clip_count, self._clip = count, None
                return None
        if not clip and text and not rules.is_link(str(text)):
            clip = ("text", str(text).encode("utf-8"))
        if not clip and not files:
            png = board.dataForType_(AppKit.NSPasteboardTypePNG)
            if png:
                clip = ("image", bytes(png))
            else:
                tiff = board.dataForType_(AppKit.NSPasteboardTypeTIFF)
                if tiff:
                    clip = ("image", _tiff_to_png(bytes(tiff)))
        if not clip and text:
            clip = ("text", str(text).encode("utf-8"))
        self._clip_count, self._clip = count, clip
        return clip

    def _copied_files(self, board):
        urls = board.readObjectsForClasses_options_(
            [NSURL], {AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True})
        return [str((url.filePathURL() or url).path()) for url in urls or []]

    def set_clipboard(self, kind, data):
        with objc.autorelease_pool():
            self._write_clipboard(kind, data)

    def _write_clipboard(self, kind, data):
        board = AppKit.NSPasteboard.generalPasteboard()
        board.clearContents()
        if kind == "text":
            board.setString_forType_(data.decode("utf-8", "ignore"), AppKit.NSPasteboardTypeString)
        else:
            board.setData_forType_(NSData.dataWithBytes_length_(data, len(data)),
                                   AppKit.NSPasteboardTypePNG)


def _boost_thread_qos():
    """Keep input threads at user-interactive QoS so macOS does not throttle them after idle."""
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        # QOS_CLASS_USER_INTERACTIVE = 0x21
        lib.pthread_set_qos_class_self_np(ctypes.c_uint(0x21), ctypes.c_int(0))
    except Exception:
        pass


def _tiff_to_png(data):
    out = io.BytesIO()
    Image.open(io.BytesIO(data)).save(out, "PNG")
    return out.getvalue()


def _file_to_png(path):
    """macOS reads every common format here, including iPhone HEIC photos."""
    try:
        image = AppKit.NSImage.alloc().initWithContentsOfFile_(path)
        return _tiff_to_png(bytes(image.TIFFRepresentation())) if image else None
    except Exception:
        log.exception("could not read the copied picture")
        return None
