"""A pretend computer, used by the tests and by --demo."""


class Fake:
    def __init__(self, os_name="windows", monitors=((0, 0, 1920, 1080),)):
        self.os_name = os_name
        self._monitors = [list(m) for m in monitors]
        self.events = []
        self.clipboard = None
        self.grabbed = False
        self.awake = False
        self.woken = 0
        self.held = True

    def start(self, engine):
        pass

    def stop(self):
        pass

    def mouse_held(self):
        return self.held

    def keep_awake(self, on):
        self.awake = on

    def wake_display(self):
        self.woken += 1

    def monitors(self):
        return self._monitors

    def warning(self):
        return ""

    def grab(self):
        self.grabbed = True

    def release(self, at=None):
        self.grabbed = False
        if at:
            self.events.append(("move", *at))

    def move_cursor(self, x, y, buttons=()):
        self.events.append(("move", x, y))

    def key(self, hid, down):
        self.events.append(("key", hid, down))

    def button(self, button, down):
        self.events.append(("button", button, down))

    def wheel(self, dx, dy):
        self.events.append(("wheel", dx, dy))

    def get_clipboard(self):
        return self.clipboard

    def set_clipboard(self, kind, data):
        self.clipboard = (kind, data)
