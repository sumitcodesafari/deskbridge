"""Encrypted links between machines, with discovery, heartbeats and reconnect."""
import ctypes
import hashlib
import hmac
import json
import logging
import os
import queue
import socket
import struct
import sys
import threading
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import normalize_code

log = logging.getLogger("deskbridge.net")

MAGIC = b"DBR1"
DISCOVERY_PORT = 24871
HEARTBEAT = 0.5
TIMEOUT = 10.0           # Wi-Fi can pause for several seconds
MAX_FRAME = 40 * 1024 * 1024


def _boost_qos():
    if sys.platform != "darwin":
        return
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.pthread_set_qos_class_self_np(ctypes.c_uint(0x21), ctypes.c_int(0))
    except Exception:
        pass


def _configure_socket(sock):
    sock.settimeout(TIMEOUT)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
    except OSError:
        pass


def master_key(code):
    return hashlib.scrypt(normalize_code(code).encode(), salt=b"deskbridge-v1",
                          n=2 ** 14, r=8, p=1, dklen=32)


def _session_key(master, salt, label):
    return HKDF(hashes.SHA256(), 32, salt, label).derive(master)


def _read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(min(size - len(data), 65536))
        if not chunk:
            raise ConnectionError("closed")
        data.extend(chunk)
    return bytes(data)


class Link:
    """One encrypted TCP connection. Messages are dicts with an optional blob."""

    def __init__(self, sock, master, outgoing):
        self.sock = sock
        self.outgoing = outgoing
        self.peer_id = None
        self.peer_ip = sock.getpeername()[0]
        self.info = {}
        self.closed = threading.Event()
        self.reason = ""             # why this side closed it
        self._queue = queue.Queue(maxsize=2000)
        _configure_socket(sock)
        mine = os.urandom(32)
        sock.sendall(MAGIC + mine)
        theirs = _read_exact(sock, 36)
        if theirs[:4] != MAGIC:
            raise ConnectionError("not a DeskBridge peer")
        theirs = theirs[4:]
        dialer, listener = (mine, theirs) if outgoing else (theirs, mine)
        salt = dialer + listener
        d_key = AESGCM(_session_key(master, salt, b"dialer"))
        l_key = AESGCM(_session_key(master, salt, b"listener"))
        self._send_cipher, self._recv_cipher = (d_key, l_key) if outgoing else (l_key, d_key)
        self._send_count = 0
        self._recv_count = 0

    def write_now(self, message, blob=b""):
        head = json.dumps(message).encode()
        plain = struct.pack(">I", len(head)) + head + blob
        nonce = self._send_count.to_bytes(12, "big")
        self._send_count += 1
        sealed = self._send_cipher.encrypt(nonce, plain, None)
        self.sock.sendall(struct.pack(">I", len(sealed)) + sealed)

    def read(self):
        size = struct.unpack(">I", _read_exact(self.sock, 4))[0]
        limit = MAX_FRAME if self.peer_id else 65536  # small until proven paired
        if size > limit:
            raise ConnectionError("frame too large")
        sealed = _read_exact(self.sock, size)
        nonce = self._recv_count.to_bytes(12, "big")
        self._recv_count += 1
        plain = self._recv_cipher.decrypt(nonce, sealed, None)
        head_len = struct.unpack(">I", plain[:4])[0]
        return json.loads(plain[4:4 + head_len]), plain[4 + head_len:]

    def send(self, message, blob=b""):
        if self.closed.is_set():
            return
        try:
            self._queue.put_nowait((message, blob))
        except queue.Full:
            self.close("sending fell too far behind")

    def writer(self):
        _boost_qos()
        held = None
        try:
            while not self.closed.is_set():
                if held:
                    (message, blob), held = held, None
                else:
                    try:
                        message, blob = self._queue.get(timeout=HEARTBEAT)
                    except queue.Empty:
                        message, blob = {"t": "ping"}, b""
                # Only the newest of several waiting mouse positions matters.
                while message["t"] == "move" and not self._queue.empty():
                    following = self._queue.get_nowait()
                    if following[0]["t"] != "move":
                        held = following
                        break
                    message, blob = following
                self.write_now(message, blob)
        except OSError as error:
            self.close(f"sending failed: {error!r}")
        finally:
            self.close()

    def close(self, reason=""):
        if not self.closed.is_set():
            self.reason = reason
            self.closed.set()
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()


class Network:
    """Keeps one live link to every paired machine it can find."""

    def __init__(self, config, hello, on_up, on_message, on_down, discovery=True):
        self.config = config
        self.hello = hello              # callable returning this machine's info
        self.on_up, self.on_message, self.on_down = on_up, on_message, on_down
        self.discovery = discovery
        self.links = {}
        self.seen = {}                  # node_id -> (host, port, last seen)
        self.status = ""
        self._lock = threading.Lock()
        self._dialing = set()
        self._dial_errors = {}
        self._stop = threading.Event()
        self.set_code(config["pairing_code"])

    def set_code(self, code):
        self._master = master_key(code)
        self._group = hmac.new(self._master, b"group", "sha256").hexdigest()[:16]
        self.drop_all()

    def start(self):
        self._server = socket.socket()
        if os.name != "nt":
            self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("0.0.0.0", self.config["port"]))
        self.port = self._server.getsockname()[1]
        self._server.listen(16)
        jobs = [self._accept_loop, self._dial_loop]
        if self.discovery:
            jobs += [self._announce_loop, self._listen_loop]
        for job in jobs:
            threading.Thread(target=job, daemon=True).start()

    def stop(self):
        self._stop.set()
        try:
            self._server.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass
        try:
            self._server.close()
        except (OSError, AttributeError):
            pass
        self.drop_all()

    def drop_all(self):
        for link in list(getattr(self, "links", {}).values()):
            link.close("restarting all links")

    def send(self, peer_id, message, blob=b""):
        link = self.links.get(peer_id)
        if link:
            link.send(message, blob)

    def broadcast(self, message, blob=b""):
        for link in list(self.links.values()):
            link.send(message, blob)

    # -- connections -------------------------------------------------------
    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                sock, _ = self._server.accept()
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(0.5)
                continue
            threading.Thread(target=self._run_link, args=(sock, False), daemon=True).start()

    def _targets(self):
        now = time.monotonic()
        for node_id, (host, port, when) in list(self.seen.items()):
            if node_id not in self.links and now - when < 3600:
                yield (host, port)
        # Where paired computers were last time, in case discovery is not working.
        for node_id, (host, port) in list(self.config["last_hosts"].items()):
            if node_id not in self.links and node_id in self.config["layout"]["positions"]:
                yield (host, port)
        for entry in self.config["manual_hosts"]:
            host, _, port = entry.strip().partition(":")
            if not host:
                continue
            address = (host, int(port) if port.isdigit() else 24870)
            if not any(l.info.get("dialed") == address for l in list(self.links.values())):
                yield address

    def _dial_loop(self):
        while not self._stop.wait(1.0):
            for address in set(self._targets()):
                if address not in self._dialing:
                    self._dialing.add(address)
                    threading.Thread(target=self._dial, args=(address,), daemon=True).start()

    def _dial(self, address):
        try:
            sock = socket.create_connection(address, timeout=3)
            self._dial_errors.pop(address, None)
            self._run_link(sock, True, address)
        except OSError as error:
            if self._dial_errors.get(address) != repr(error):   # only when it changes
                self._dial_errors[address] = repr(error)
                log.info("cannot reach %s:%s: %r", *address, error)
        finally:
            self._dialing.discard(address)

    def _run_link(self, sock, outgoing, address=None):
        _boost_qos()
        link = None
        registered = False
        try:
            link = Link(sock, self._master, outgoing)
            my_id = self.config["node_id"]
            link.write_now(dict(self.hello(), t="hello", port=self.port))
            message, _ = link.read()
            if message.get("t") != "hello" or message["id"] == my_id:
                return
            link.peer_id = message["id"]
            link.info = dict(message, dialed=address)
            with self._lock:
                old = self.links.get(link.peer_id)
                # If both sides dialed at once, both keep the lower id's connection.
                preferred = outgoing == (my_id < link.peer_id)
                if old and not old.closed.is_set() and not preferred:
                    old.info["dialed"] = old.info.get("dialed") or address
                    return
                self.links[link.peer_id] = link
                registered = True
            if old:
                old.close("replaced by a newer connection")
            self.status = ""
            log.info("connected to %s at %s", link.info.get("name"), link.peer_ip)
            seen_at = [link.peer_ip, int(link.info.get("port", 24870))]
            if self.config["last_hosts"].get(link.peer_id) != seen_at:
                self.config["last_hosts"] = dict(self.config["last_hosts"],
                                                 **{link.peer_id: seen_at})
            threading.Thread(target=link.writer, daemon=True).start()
            self.on_up(link.peer_id, link.info)
            while not link.closed.is_set():
                message, blob = link.read()
                if message.get("t") != "ping":
                    self.on_message(link.peer_id, message, blob)
        except (OSError, ValueError, KeyError) as error:
            log.info("link ended: %s", link.reason if link and link.reason else repr(error))
        except Exception as error:  # includes a wrong pairing code (InvalidTag)
            if type(error).__name__ == "InvalidTag":
                self.status = "A computer tried to connect with a different pairing code."
            else:
                log.exception("link failed")
        finally:
            if link:
                link.close()
            else:
                sock.close()
            if registered:
                with self._lock:
                    current = self.links.get(link.peer_id) is link
                    if current:
                        del self.links[link.peer_id]
                if current:
                    self.on_down(link.peer_id)

    # -- discovery ---------------------------------------------------------
    def _announce_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        while not self._stop.wait(2.0):
            data = json.dumps({"g": self._group, "id": self.config["node_id"],
                               "p": self.port}).encode()
            targets = {"255.255.255.255"}
            try:
                for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                    targets.add(item[4][0].rsplit(".", 1)[0] + ".255")
            except OSError:
                pass
            for host in targets:
                try:
                    sock.sendto(data, (host, DISCOVERY_PORT))
                except OSError:
                    pass

    def _listen_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", DISCOVERY_PORT))
        except OSError:
            self.status = "Automatic discovery is unavailable. Add addresses by hand."
            return
        sock.settimeout(1.0)
        while not self._stop.is_set():
            try:
                data, (host, _) = sock.recvfrom(1024)
                beacon = json.loads(data)
                if beacon["g"] == self._group and beacon["id"] != self.config["node_id"]:
                    self.seen[beacon["id"]] = (host, int(beacon["p"]), time.monotonic())
            except (OSError, ValueError, KeyError, TypeError):
                continue
