import sys


def load():
    if sys.platform == "win32":
        from .windows import Windows
        return Windows()
    if sys.platform == "darwin":
        from .mac import Mac
        return Mac()
    raise SystemExit("DeskBridge runs on Windows and macOS. Use --demo to try the settings page.")
