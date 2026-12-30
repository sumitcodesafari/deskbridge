"""Entry point: one copy runs in the background; opening it again shows settings."""
import argparse
import json
import logging
import logging.handlers
import signal
import sys
import threading
import urllib.request
import webbrowser

from . import web
from .config import Config
from .engine import Engine
from .updater import UpdateManager


def running_url(config):
    """The settings address of a copy that is already running, if there is one."""
    try:
        port, token = web.token_file(config).read_text(encoding="utf-8").split()
        request = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/state",
                                         headers={"X-Token": token})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=2):
            return f"http://127.0.0.1:{int(port)}/#{token}"
    except (OSError, ValueError):
        return None


def show_running(url):
    """Bring the window of the copy that is already open to the front."""
    base, token = url.split("/#")
    request = urllib.request.Request(base + "/api/show", data=json.dumps({}).encode(),
                                     headers={"X-Token": token})
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=3)
    except OSError:
        webbrowser.open(url)


def load_window_library():
    """The native window toolkit, or None so that the browser is used instead."""
    try:
        import webview
        if sys.platform == "win32":
            import webview.platforms.winforms  # noqa: F401  (fails early if unusable)
        elif sys.platform == "darwin":
            import webview.platforms.cocoa     # noqa: F401
        return webview
    except Exception:
        logging.exception("no native window available")
        return None


def run_window(webview, server, engine, done, background):
    window = webview.create_window("DeskBridge", server.url, width=980, height=680,
                                   min_size=(760, 540), minimized=background)

    def show():
        window.restore()
        window.show()

    server.on_show = show
    server.on_quit = lambda: (done.set(), window.destroy())
    window.events.closing += lambda: engine.go_home()
    webview.start()         # returns when the window is closed


def self_test():
    """Used by the build: is everything the packaged app needs really inside it?"""
    from . import platforms
    platforms.load()
    return 0 if load_window_library() and web.PAGE.exists() else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="DeskBridge")
    parser.add_argument("--background", action="store_true", help="do not open the settings page")
    parser.add_argument("--demo", action="store_true", help="pretend computer, for trying the page")
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    args, _ = parser.parse_known_args(argv)
    if args.self_test:
        return self_test()

    config = Config()
    existing = running_url(config)
    if existing:
        if not args.background:
            show_running(existing)
        return 0

    handler = logging.handlers.RotatingFileHandler(
        config.path.with_name("deskbridge.log"), maxBytes=500_000, backupCount=1)
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.demo:
            from .platforms.fake import Fake
            platform = Fake()
        else:
            from . import platforms
            platform = platforms.load()
        engine = Engine(config, platform)
        done = threading.Event()
        server = web.Server(engine, done.set)
        updater = UpdateManager(config, lambda: server.on_quit())
        server.updater = updater
        engine.start()
        updater.start_background_check()
    except Exception:
        logging.exception("could not start")
        raise
    threading.Thread(target=server.serve, daemon=True).start()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: done.set())
    webview = load_window_library()
    if webview:
        try:
            run_window(webview, server, engine, done, args.background)
        except Exception:
            logging.exception("window failed, using the browser")
            server.on_show, server.on_quit = None, done.set
            webview = None
    if not webview:
        print("Settings:", server.url, flush=True)
        if not args.background:
            webbrowser.open(server.url)
        if hasattr(platform, "run_main"):       # macOS
            platform.run_main(done, lambda: webbrowser.open(server.url))
        else:
            while not done.wait(0.5):
                pass
    engine.stop()
    web.token_file(config).unlink(missing_ok=True)
    return 0
