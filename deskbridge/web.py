"""The settings window: a page served only to this computer."""
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, addresses, autostart
from .config import new_pairing_code, normalize_code

UI_PORT = 24872
PAGE = Path(__file__).with_name("ui.html")


def token_file(config):
    return config.path.with_name("ui-token")


class Server:
    def __init__(self, engine, on_quit, port=UI_PORT, updater=None):
        self.engine = engine
        self.on_quit = on_quit
        self.updater = updater
        self.on_show = None          # set when there is an app window
        self.token = secrets.token_urlsafe(24)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self.httpd.server_address[1]
        path = token_file(engine.config)
        path.write_text(f"{self.port} {self.token}", encoding="utf-8")
        path.chmod(0o600)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/#{self.token}"

    def serve(self):
        self.httpd.serve_forever()

    def state(self):
        config = self.engine.config
        data = dict(self.engine.status(), settings={
            "name": config["name"], "pairing_code": config["pairing_code"],
            "manual_hosts": config["manual_hosts"],
            "share_clipboard": config["share_clipboard"],
            "swap_cmd_ctrl": config["swap_cmd_ctrl"],
            "notifications": config["notifications"],
            "keep_awake": config["keep_awake"],
            "auto_update": config["auto_update"],
            "autostart": autostart.enabled(),
            "autostart_supported": autostart.supported(),
            "port": config["port"],
            "addresses": addresses.local(),
            "version": __version__,
        })
        if self.updater:
            data["update"] = self.updater.status()
        return data

    def apply(self, path, body):
        engine, config = self.engine, self.engine.config
        if path == "/api/layout":
            positions = {str(k): [int(v[0]), int(v[1])] for k, v in body["positions"].items()}
            engine.set_positions(positions)
        elif path == "/api/source":
            if body["id"] and body["id"] not in config["layout"]["positions"]:
                raise ValueError("Unknown computer.")
            engine.set_source(body["id"])
        elif path == "/api/speed":
            if body["id"] not in config["layout"]["positions"]:
                raise ValueError("Unknown computer.")
            engine.set_speed(body["id"], float(body["speed"]))
        elif path == "/api/show":
            if not self.on_show:
                raise ValueError("No window.")
            self.on_show()
        elif path == "/api/forget":
            engine.forget(body["id"])
        elif path == "/api/settings":
            if "pairing_code" in body:
                code = body["pairing_code"].strip().upper()
                if len(normalize_code(code)) < 16:
                    raise ValueError("The pairing code needs all 16 characters.")
                if code != config["pairing_code"]:
                    config["pairing_code"] = code
                    engine.net.set_code(code)
            if "name" in body and body["name"].strip():
                config["name"] = body["name"].strip()[:40]
                data = config["layout"]
                data["names"][config["node_id"]] = config["name"]
                engine.set_positions(data["positions"])
            if "manual_hosts" in body:
                config["manual_hosts"] = [h.strip() for h in body["manual_hosts"] if h.strip()]
            for flag in ("share_clipboard", "swap_cmd_ctrl", "notifications", "keep_awake", "auto_update"):
                if flag in body:
                    config[flag] = bool(body[flag])
            if "autostart" in body:
                autostart.set_enabled(bool(body["autostart"]))
        elif path == "/api/new-code":
            config["pairing_code"] = new_pairing_code()
            engine.net.set_code(config["pairing_code"])
        elif path == "/api/update/check":
            if self.updater:
                self.updater.check_async()
        elif path == "/api/update/install":
            if self.updater:
                self.updater.install_async()
        elif path == "/api/update/ignore":
            if self.updater:
                self.updater.ignore_update()
        elif path == "/api/quit":
            threading.Timer(0.3, self.on_quit).start()
        else:
            raise KeyError(path)

    def _handler(server):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body, kind="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def allowed(self):
                # The Host check stops other websites reaching us by DNS tricks.
                host = self.headers.get("Host", "")
                token = self.headers.get("X-Token", "")
                return (host == f"127.0.0.1:{server.port}"
                        and secrets.compare_digest(token.encode(), server.token.encode()))

            def do_GET(self):
                if self.path == "/":
                    self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                elif self.path == "/api/state" and self.allowed():
                    self.reply(200, server.state())
                else:
                    self.reply(403, {"error": "Not allowed"})

            def do_POST(self):
                if not self.allowed():
                    return self.reply(403, {"error": "Not allowed"})
                try:
                    size = min(int(self.headers.get("Content-Length", 0)), 100_000)
                    body = json.loads(self.rfile.read(size) or b"{}")
                    server.apply(self.path, body)
                    self.reply(200, server.state())
                except (ValueError, KeyError, OSError, TypeError, AttributeError) as error:
                    self.reply(400, {"error": str(error)})

        return Handler
