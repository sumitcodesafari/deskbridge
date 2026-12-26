"""Entry point: one copy runs in the background; opening it again shows settings."""
import argparse
import logging
import logging.handlers
import signal
import threading
import urllib.request
import webbrowser

from . import web
from .config import Config
from .engine import Engine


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


def main(argv=None):
    parser = argparse.ArgumentParser(prog="DeskBridge")
    parser.add_argument("--background", action="store_true", help="do not open the settings page")
    parser.add_argument("--demo", action="store_true", help="pretend computer, for trying the page")
    args, _ = parser.parse_known_args(argv)

    config = Config()
    existing = running_url(config)
    if existing:
        if not args.background:
            webbrowser.open(existing)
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
        engine.start()
    except Exception:
        logging.exception("could not start")
        raise
    threading.Thread(target=server.serve, daemon=True).start()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: done.set())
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
