"""Decides where the keyboard and mouse are, and keeps machines in step."""
import hashlib
import json
import logging
import threading
import time

from . import addresses, keys, layout, notify
from .net import Network

log = logging.getLogger("deskbridge.engine")

MAX_CLIP = 30 * 1024 * 1024


class Engine:
    def __init__(self, config, platform, discovery=True):
        self.config = config
        self.platform = platform
        self.net = Network(config, self.hello, self.peer_up, self.message,
                           self.peer_down, discovery)
        self.lock = threading.RLock()
        self.target = None          # machine we are controlling, or None
        self.controller = None      # machine controlling us, or None
        self.cursor = (0, 0)        # our idea of the cursor on the target
        self.local_keys = set()     # keys pressed while input was local
        self.local_buttons = set()
        self.remote_keys = {}       # physical key -> key sent to target
        self.remote_buttons = set()
        self.injected_keys = set()  # held down here on a controller's behalf
        self.injected_buttons = set()
        self._clip_hash = None
        self._clip_lock = threading.Lock()
        self._no_switch_until = 0.0
        self._touch = (0.0, 0)      # when, and how far, the local mouse moved
        self._monitors = None
        self.last_mouse = (0, 0)
        self._edge_logged = 0.0
        self._remainder = [0.0, 0.0]    # fractions of a pixel left by mouse speed
        self.notices = notify.Notices(config)
        self._stop = threading.Event()
        self._remember_self()

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        self.net.start()
        self.platform.start(self)
        clip = self.platform.get_clipboard()
        if clip:
            self._clip_hash = self._digest(*clip)
        threading.Thread(target=self._watch, daemon=True).start()

    def stop(self):
        self._stop.set()
        with self.lock:
            self.go_home()
            self._release_injected()
        self.net.stop()
        self.platform.stop()

    def _watch(self):
        last = time.time()
        known, checked = None, 0.0
        while not self._stop.wait(0.5):
            now = time.time()
            if now - last > 5:      # the computer slept: start the links again
                log.info("woke from sleep, reconnecting")
                with self.lock:
                    self.go_home()
                    self._release_injected()
                self.net.drop_all()
            last = now
            try:    # stay reachable while another computer is connected
                self.platform.keep_awake(self.config["keep_awake"] and bool(self.net.links))
            except Exception:
                log.exception("keep awake failed")
            if now - checked > 10:              # for troubleshooting
                checked = now
                found = addresses.local()
                if found != known:
                    known = found
                    log.info("this computer's addresses: %s", ", ".join(found) or "NONE")
            monitors = [list(m) for m in self.platform.monitors()]
            if monitors != self._monitors:      # screen added, removed or resized
                self._monitors = monitors
                self.net.broadcast({"t": "monitors", "monitors": monitors})
            try:
                with self._clip_lock:
                    self.check_clipboard()
            except Exception:
                log.exception("clipboard check failed")

    # -- machines and layout -----------------------------------------------
    def hello(self):
        return {"id": self.config["node_id"], "name": self.config["name"],
                "os": self.platform.os_name, "monitors": self.platform.monitors(),
                "layout": self.config["layout"]}

    def _remember_self(self):
        with self.lock:
            data = self.config["layout"]
            me = self.config["node_id"]
            data["names"][me] = self.config["name"]
            if me not in data["positions"]:
                data["positions"][me] = layout.free_cell(data["positions"])
            self.config.save()

    def _merge_layout(self, other):
        """Newest arrangement wins; machines it does not know about are kept."""
        with self.lock:
            mine = self.config["layout"]
            def rank(item):     # same answer on every machine, even on a tie
                return (item["version"], json.dumps(item["positions"], sort_keys=True))
            newer, older = (other, mine) if rank(other) > rank(mine) else (mine, other)
            removed = set(newer.get("removed", []))
            positions = {k: list(v) for k, v in newer["positions"].items() if k not in removed}
            for node_id, cell in sorted(older["positions"].items()):
                if node_id not in positions and node_id not in removed:
                    taken = list(cell) in positions.values()
                    positions[node_id] = layout.free_cell(positions) if taken else list(cell)
            merged = {"version": newer["version"], "positions": positions,
                      "names": {**older["names"], **newer["names"]},
                      "removed": sorted(removed), "source": newer.get("source", ""),
                      "speed": {**older.get("speed", {}), **newer.get("speed", {})}}
            changed = merged != mine
            if changed:
                self.config["layout"] = merged
            return changed

    def set_positions(self, positions, removed=None):
        with self.lock:
            cells = [tuple(v) for v in positions.values()]
            if len(cells) != len(set(cells)):
                raise ValueError("Two computers cannot share a place.")
            data = self.config["layout"]
            self.config["layout"] = dict(
                data, positions=positions, version=max(data["version"] + 1, int(time.time())),
                removed=data.get("removed", []) if removed is None else removed)
            self.go_home()
        self.net.broadcast({"t": "layout", "layout": self.config["layout"]})

    def forget(self, node_id):
        if node_id == self.config["node_id"] or node_id in self.net.links:
            return
        data = self.config["layout"]
        positions = {k: v for k, v in data["positions"].items() if k != node_id}
        data["names"].pop(node_id, None)
        if data.get("source") == node_id:
            data["source"] = ""
        self.set_positions(positions, sorted(set(data.get("removed", [])) | {node_id}))

    def peer_up(self, peer_id, info):
        if self._merge_layout(info["layout"]):
            self.net.broadcast({"t": "layout", "layout": self.config["layout"]})
        with self.lock:
            data = self.config["layout"]
            data["names"][peer_id] = info["name"]
            if peer_id not in data["positions"]:
                data["positions"][peer_id] = layout.free_cell(data["positions"])
            self.config.save()
            removed = data.get("removed", [])
        if peer_id in removed:      # a removed computer came back
            self.set_positions(data["positions"], [r for r in removed if r != peer_id])
        self.notices.connected(peer_id, info["name"])
        self.net.send(peer_id, {"t": "layout", "layout": self.config["layout"]})

    def peer_down(self, peer_id):
        if not self._stop.is_set():
            self.notices.disconnected(
                peer_id, self.config["layout"]["names"].get(peer_id, "A computer"))
        with self.lock:
            if self.target == peer_id:
                self.go_home()
            if self.controller == peer_id:
                self._release_injected()

    # -- messages from other machines --------------------------------------
    def message(self, peer_id, msg, blob):
        kind = msg.get("t")
        if kind == "clip":
            with self._clip_lock:
                self._receive_clipboard(msg, blob)
            return
        with self.lock:
            if kind == "monitors":
                link = self.net.links.get(peer_id)
                if link:
                    link.info["monitors"] = msg["monitors"]
            elif kind == "layout":
                if self._merge_layout(msg["layout"]):
                    self.net.broadcast({"t": "layout", "layout": self.config["layout"]})
            elif kind == "enter":
                self.go_home()
                if self.controller != peer_id:
                    self._release_injected()
                self.controller = peer_id
                self.platform.wake_display()    # the screen may have turned off
                self.platform.move_cursor(msg["x"], msg["y"])
            elif kind == "takeback":
                if self.target == peer_id:
                    self.go_home()
            elif peer_id != self.controller:
                return
            elif kind == "move":
                self.platform.move_cursor(msg["x"], msg["y"], self.injected_buttons)
            elif kind == "key":
                if msg["down"]:
                    self.injected_keys.add(msg["k"])
                else:
                    self.injected_keys.discard(msg["k"])
                self.platform.key(msg["k"], msg["down"])
            elif kind == "button":
                if msg["down"]:
                    self.injected_buttons.add(msg["b"])
                else:
                    self.injected_buttons.discard(msg["b"])
                self.platform.button(msg["b"], msg["down"])
            elif kind == "wheel":
                self.platform.wheel(msg["dx"], msg["dy"])
            elif kind == "leave":
                self._release_injected()

    def _release_injected(self):
        """Never leave a key or button stuck down."""
        for key in list(self.injected_keys):
            self.platform.key(key, False)
        for button in list(self.injected_buttons):
            self.platform.button(button, False)
        self.injected_keys.clear()
        self.injected_buttons.clear()
        self.controller = None

    # -- switching ---------------------------------------------------------
    def _may_control(self):
        source = self.config["layout"].get("source", "")
        return not source or source == self.config["node_id"]

    def set_source(self, node_id):
        """Choose whose keyboard and mouse drive the others ("" means any)."""
        with self.lock:
            data = self.config["layout"]
            self.config["layout"] = dict(data, source=node_id,
                                         version=max(data["version"] + 1, int(time.time())))
            self.go_home()
        self.net.broadcast({"t": "layout", "layout": self.config["layout"]})

    def set_speed(self, node_id, speed):
        """How fast the pointer moves while controlling that computer."""
        with self.lock:
            data = self.config["layout"]
            speeds = dict(data.get("speed", {}), **{node_id: min(max(speed, 0.25), 3.0)})
            self.config["layout"] = dict(data, speed=speeds,
                                         version=max(data["version"] + 1, int(time.time())))
        self.net.broadcast({"t": "layout", "layout": self.config["layout"]})

    def _scaled(self, dx, dy):
        speed = self.config["layout"].get("speed", {}).get(self.target, 1.0)
        out = []
        for axis, delta in enumerate((dx, dy)):
            total = delta * speed + self._remainder[axis]
            out.append(int(total))
            self._remainder[axis] = total - int(total)
        return out

    def _peer(self, node_id):
        link = self.net.links.get(node_id)
        return link.info if link and not link.closed.is_set() else None

    def _enter(self, node_id, x, y):
        self.target = node_id
        self.cursor = (x, y)
        self._no_switch_until = time.monotonic() + 0.15
        self.net.send(node_id, {"t": "enter", "x": x, "y": y})

    def _leave_target(self):
        for sent in self.remote_keys.values():
            self.net.send(self.target, {"t": "key", "k": sent, "down": False})
        for button in self.remote_buttons:
            self.net.send(self.target, {"t": "button", "b": button, "down": False})
        self.net.send(self.target, {"t": "leave"})
        self.remote_keys.clear()
        self.remote_buttons.clear()
        self.target = None

    def go_home(self, at=None):
        """Give the keyboard and mouse back to this machine."""
        with self.lock:
            if self.target is None:
                return
            self._leave_target()
            self._no_switch_until = time.monotonic() + 0.15
            self.platform.release(at)

    def _switch(self, edge, from_monitors, x, y):
        here = self.target or self.config["node_id"]
        other = layout.neighbor(self.config["layout"]["positions"], here, edge)
        if other is None or time.monotonic() < self._no_switch_until:
            return False
        if other == self.config["node_id"]:
            self.go_home(layout.entry_point(from_monitors, x, y, edge, self.platform.monitors()))
            return True
        info = self._peer(other)
        if not info:
            return False
        point = layout.entry_point(from_monitors, x, y, edge, info["monitors"])
        if self.target:
            self._leave_target()
        else:
            self.platform.grab()
        log.info("mouse left by the %s edge to %s", edge, info.get("name"))
        self._enter(other, *point)
        return True

    # -- physical input, called by the platform; True means "swallow it" ---
    def on_move(self, x, y, dx, dy):
        with self.lock:
            if self.target is None:
                if self.controller:
                    now = time.monotonic()
                    when, travelled = self._touch
                    travelled = abs(dx) + abs(dy) + (travelled if now - when < 0.5 else 0)
                    self._touch = (now, travelled)
                    if travelled < 8:       # ignore a resting hand on a touchpad
                        return False
                    # Someone at this computer touched the mouse: they take over.
                    self.net.send(self.controller, {"t": "takeback"})
                    self._release_injected()
                if self.local_buttons:      # do not switch while dragging
                    if self.platform.mouse_held():
                        return False
                    self.local_buttons.clear()      # a release was missed
                monitors = self.platform.monitors()
                self.last_mouse = (x, y)
                edges = layout.pushed_edges(monitors, x, y, dx, dy)
                if not edges or not self._may_control():
                    return False
                if any(self._switch(edge, monitors, x, y) for edge in edges):
                    return True
                if time.monotonic() - self._edge_logged > 2:    # for troubleshooting
                    self._edge_logged = time.monotonic()
                    log.info("no computer at edge %s: mouse %s,%s moved %s,%s screens %s",
                             edges, x, y, dx, dy, monitors)
                return False
            info = self._peer(self.target)
            if not info:
                self.go_home()
                return False
            nx, ny, edge = layout.move(info["monitors"], *self.cursor, *self._scaled(dx, dy))
            self.cursor = (nx, ny)
            if edge and not self.remote_buttons and self._switch(edge, info["monitors"], nx, ny):
                return True
            self.net.send(self.target, {"t": "move", "x": nx, "y": ny})
            return True

    def on_button(self, button, down):
        with self.lock:
            if self.target is None or (not down and button in self.local_buttons):
                (self.local_buttons.add if down else self.local_buttons.discard)(button)
                return False
            (self.remote_buttons.add if down else self.remote_buttons.discard)(button)
            self.net.send(self.target, {"t": "button", "b": button, "down": down})
            return True

    def on_wheel(self, dx, dy):
        with self.lock:
            if self.target is None:
                return False
            self.net.send(self.target, {"t": "wheel", "dx": dx, "dy": dy})
            return True

    def on_key(self, key, down):
        with self.lock:
            held = self.local_keys | set(self.remote_keys)
            ctrl = held & {keys.LCTRL, keys.RCTRL}
            alt = held & {keys.LALT, keys.RALT}
            shift = held & {keys.LSHIFT, keys.RSHIFT}
            if down and key == keys.ESCAPE and ctrl and alt and shift and self.target:
                self.go_home()      # emergency way back
                return True
            if self.target is None or (not down and key in self.local_keys):
                (self.local_keys.add if down else self.local_keys.discard)(key)
                return False
            if down:
                info = self._peer(self.target)
                if not info:
                    self.go_home()
                    return False
                sent = keys.translate(key, self.platform.os_name, info["os"],
                                      self.config["swap_cmd_ctrl"])
                self.remote_keys[key] = sent
            else:
                sent = self.remote_keys.pop(key, None)
                if sent is None:
                    return True
            self.net.send(self.target, {"t": "key", "k": sent, "down": down})
            return True

    # -- clipboard ---------------------------------------------------------
    @staticmethod
    def _digest(kind, data):
        return kind + hashlib.sha256(data).hexdigest()

    def check_clipboard(self):
        if not self.config["share_clipboard"]:
            return
        clip = self.platform.get_clipboard()
        if not clip or len(clip[1]) > MAX_CLIP:
            return
        digest = self._digest(*clip)
        if digest != self._clip_hash:
            self._clip_hash = digest
            self.net.broadcast({"t": "clip", "kind": clip[0]}, clip[1])

    def _receive_clipboard(self, msg, blob):
        if not self.config["share_clipboard"] or msg["kind"] not in ("text", "image"):
            return
        self.platform.set_clipboard(msg["kind"], blob)
        # Remember what the system now holds, so it is not echoed back.
        clip = self.platform.get_clipboard()
        self._clip_hash = self._digest(*(clip or (msg["kind"], blob)))

    # -- for the settings window -------------------------------------------
    def status(self):
        with self.lock:
            data = self.config["layout"]
            me = self.config["node_id"]
            machines = []
            for node_id, cell in data["positions"].items():
                info = self._peer(node_id)
                link = self.net.links.get(node_id)
                if node_id == me:
                    ips = addresses.local()
                else:
                    ips = [link.peer_ip] if info and link else []
                machines.append({
                    "ips": ips,
                    "speed": data.get("speed", {}).get(node_id, 1.0),
                    "id": node_id, "name": data["names"].get(node_id, "computer"),
                    "cell": cell, "me": node_id == me,
                    "online": node_id == me or info is not None,
                    "os": self.platform.os_name if node_id == me else (info or {}).get("os", ""),
                })
            screens = ", ".join(f"{w}x{h} at {x},{y}" for x, y, w, h in self.platform.monitors())
            return {"source": data.get("source", ""),
                    "screens": f"Screens: {screens}. Mouse: {self.last_mouse[0]},{self.last_mouse[1]}",
                    "machines": machines, "target": self.target,
                    "controller": self.controller,
                    "warning": self.platform.warning() or self.net.status}
