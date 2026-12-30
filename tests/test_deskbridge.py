import socket
import tempfile
import time
import unittest

from unittest import mock

from deskbridge import keys, layout, notify, updater
from deskbridge.config import Config
from deskbridge.engine import Engine
from deskbridge.platforms.fake import Fake

CODE = "ABCD-EFGH-JKLM-NPQR"


def wait_for(check, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Notices(unittest.TestCase):
    def test_short_drop_is_silent_and_long_drop_is_reported(self):
        shown = []
        notices = notify.Notices({"notifications": True}, show=shown.append, delay=0.2)
        notices.connected("b", "Mac")
        notices.disconnected("b", "Mac")
        notices.connected("b", "Mac")
        time.sleep(0.5)
        self.assertEqual(shown, ["Mac connected"])
        notices.disconnected("b", "Mac")
        self.assertTrue(wait_for(lambda: shown[-1] == "Mac disconnected", 2))


class Geometry(unittest.TestCase):
    def test_edges_with_two_monitors(self):
        monitors = [[0, 0, 1920, 1080], [1920, 0, 1280, 720]]
        self.assertIsNone(layout.pushed_edge(monitors, 1919, 100, 5, 0))  # other monitor there
        self.assertEqual(layout.pushed_edge(monitors, 3199, 100, 5, 0), "right")
        self.assertEqual(layout.pushed_edge(monitors, 1919, 900, 5, 0), "right")  # below it
        self.assertEqual(layout.move(monitors, 10, 10, -50, 0), (0, 10, "left"))

    def test_entry_keeps_height(self):
        a, b = [[0, 0, 1000, 1000]], [[0, 0, 2000, 500]]
        x, y = layout.entry_point(a, 999, 500, "right", b)
        self.assertEqual(x, 2)
        self.assertAlmostEqual(y, 250, delta=1)

    def test_cmd_ctrl_swap(self):
        self.assertEqual(keys.translate(keys.LGUI, "mac", "windows", True), keys.LCTRL)
        self.assertEqual(keys.translate(keys.LCTRL, "windows", "mac", True), keys.LGUI)
        self.assertEqual(keys.translate(keys.LCTRL, "windows", "windows", True), keys.LCTRL)

    def test_key_tables_round_trip(self):
        for table, reverse in ((keys.WINDOWS, keys.WINDOWS_REVERSE), (keys.MAC, keys.MAC_REVERSE)):
            self.assertEqual(len(table), len(reverse), "two keys share one code")


class Links(unittest.TestCase):
    """Real engines and real encrypted sockets; only the screens and input are fake."""

    def setUp(self):
        self.engines = []
        self.dirs = []

    def tearDown(self):
        for engine in self.engines:
            engine.stop()
        for directory in self.dirs:
            directory.cleanup()

    def make(self, node_id, os_name="windows", port=None, code=CODE, peers=()):
        directory = tempfile.TemporaryDirectory()
        self.dirs.append(directory)
        config = Config(directory.name)
        config.data.update(node_id=node_id, name=node_id, pairing_code=code,
                           port=port or free_port(),
                           manual_hosts=[f"127.0.0.1:{p}" for p in peers],
                           notifications=False,
                           layout={"version": 0, "positions": {}, "names": {}})
        engine = Engine(config, Fake(os_name), discovery=False)
        engine.start()
        self.engines.append(engine)
        return engine

    def pair(self):
        a = self.make("aaa")
        b = self.make("bbb", "mac", peers=[a.net.port])
        self.assertTrue(wait_for(lambda: "bbb" in a.net.links and "aaa" in b.net.links))
        same = lambda: a.config["layout"]["positions"] == b.config["layout"]["positions"]
        self.assertTrue(wait_for(same), "the two computers show different arrangements")
        a.set_positions({"aaa": [0, 0], "bbb": [1, 0]})
        self.assertTrue(wait_for(lambda: b.config["layout"]["positions"]["bbb"] == [1, 0]))
        time.sleep(0.2)
        return a, b

    def cross(self, a):
        self.assertTrue(a.on_move(1919, 500, 8, 0))
        self.assertEqual(a.target, "bbb")
        time.sleep(0.2)

    def test_control_and_return(self):
        a, b = self.pair()
        self.cross(a)
        self.assertTrue(a.platform.grabbed)
        self.assertTrue(a.on_key(keys.LCTRL, True))
        self.assertTrue(a.on_key(0x06, True))
        self.assertTrue(wait_for(lambda: ("key", 0x06, True) in b.platform.events))
        self.assertIn(("key", keys.LGUI, True), b.platform.events)   # Ctrl became Cmd
        a.on_move(0, 0, -500, 0)
        self.assertIsNone(a.target)
        self.assertFalse(a.platform.grabbed)
        self.assertTrue(wait_for(lambda: not b.injected_keys))       # nothing stuck

    def test_emergency_hotkey(self):
        a, _ = self.pair()
        self.cross(a)
        for key in (keys.LCTRL, keys.LALT, keys.LSHIFT, keys.ESCAPE):
            a.on_key(key, True)
        self.assertIsNone(a.target)

    def test_dropped_link_releases_and_reconnects(self):
        a, b = self.pair()
        self.cross(a)
        a.on_key(0x04, True)
        self.assertTrue(wait_for(lambda: 0x04 in b.injected_keys))
        old = a.net.links["bbb"]
        old.close()
        self.assertTrue(wait_for(lambda: a.target is None and not b.injected_keys))
        self.assertTrue(wait_for(lambda: a.net.links.get("bbb") not in (None, old)))

    def test_peer_restart_is_found_again(self):
        a, b = self.pair()
        port = a.net.port
        a.stop()
        self.engines.remove(a)
        self.assertTrue(wait_for(lambda: "aaa" not in b.net.links))
        self.make("aaa", port=port)
        self.assertTrue(wait_for(lambda: "aaa" in b.net.links))

    def test_both_dial_at_once(self):
        first, second = free_port(), free_port()
        a = self.make("aaa", port=first, peers=[second])
        b = self.make("bbb", port=second, peers=[first])
        self.assertTrue(wait_for(lambda: "bbb" in a.net.links and "aaa" in b.net.links))
        time.sleep(4)
        link = a.net.links.get("bbb")
        self.assertIsNotNone(link)
        time.sleep(3)
        self.assertIs(a.net.links.get("bbb"), link, "the link keeps being replaced")

    def test_clipboard_to_every_machine(self):
        a, b = self.pair()
        c = self.make("ccc", peers=[a.net.port, b.net.port])
        self.assertTrue(wait_for(lambda: len(c.net.links) == 2))
        a.platform.clipboard = ("image", b"\x89PNG" + bytes(2_000_000))
        self.assertTrue(wait_for(lambda: b.platform.clipboard == a.platform.clipboard
                                 and c.platform.clipboard == a.platform.clipboard))

    def test_three_machines_in_a_chain(self):
        a, b = self.pair()
        c = self.make("ccc", peers=[a.net.port, b.net.port])
        self.assertTrue(wait_for(lambda: len(c.net.links) == 2 and len(a.net.links) == 2))
        time.sleep(0.3)
        a.set_positions({"aaa": [0, 0], "bbb": [1, 0], "ccc": [1, 1]})
        self.cross(a)
        a.on_move(0, 0, 0, 5000)
        self.assertEqual(a.target, "ccc")

    def test_removed_computer_stays_removed(self):
        a, b = self.pair()
        c = self.make("ccc", peers=[a.net.port, b.net.port])
        everyone = lambda: all("ccc" in e.config["layout"]["positions"] for e in (a, b))
        self.assertTrue(wait_for(everyone))
        c.stop()
        self.engines.remove(c)
        self.assertTrue(wait_for(lambda: "ccc" not in a.net.links and "ccc" not in b.net.links))
        a.forget("ccc")
        time.sleep(1)
        for engine in (a, b):
            self.assertNotIn("ccc", engine.config["layout"]["positions"])

    def test_missed_button_release_does_not_block_crossing(self):
        a, _ = self.pair()
        a.on_button("left", True)
        self.assertFalse(a.on_move(1919, 500, 8, 0))     # really dragging
        a.platform.held = False                          # released, event lost
        self.cross(a)

    def test_slow_mouse_takes_control_back(self):
        a, b = self.pair()
        self.cross(a)
        self.assertTrue(wait_for(lambda: b.controller == "aaa"))
        for _ in range(10):
            b.on_move(500, 500, 1, 0)
        self.assertIsNone(b.controller)
        self.assertTrue(wait_for(lambda: a.target is None))

    def test_only_newest_position_is_sent_and_order_is_kept(self):
        a, b = self.pair()
        self.cross(a)
        for _ in range(500):
            a.on_move(0, 0, 1, 0)
        a.on_key(0x04, True)
        self.assertTrue(wait_for(lambda: ("key", 0x04, True) in b.platform.events))
        events = b.platform.events
        before = [e for e in events[:events.index(("key", 0x04, True))] if e[0] == "move"]
        self.assertEqual(before[-1][1], a.cursor[0])

    def test_addresses_are_shown(self):
        a, _ = self.pair()
        ips = {m["id"]: m["ips"] for m in a.status()["machines"]}
        self.assertEqual(ips["bbb"], ["127.0.0.1"])

    def test_bottom_corner_crosses_to_computer_below(self):
        a, b = self.pair()
        a.set_positions({"aaa": [0, 0], "bbb": [0, 1]})
        time.sleep(0.3)
        self.assertTrue(a.on_move(1919, 1079, 9, 4))     # mostly sideways, still crosses
        self.assertEqual(a.target, "bbb")

    def test_chosen_keyboard_and_mouse(self):
        a, b = self.pair()
        a.set_source("bbb")
        self.assertFalse(a.on_move(1919, 500, 8, 0))
        self.assertTrue(wait_for(lambda: b.config["layout"].get("source") == "bbb"))
        time.sleep(0.2)
        self.assertTrue(b.on_move(0, 500, -8, 0))

    def test_mouse_speed(self):
        a, b = self.pair()
        a.set_speed("bbb", 0.5)
        self.assertTrue(wait_for(lambda: b.config["layout"].get("speed", {}).get("bbb") == 0.5))
        self.cross(a)
        start = a.cursor[0]
        for _ in range(100):
            a.on_move(0, 0, 1, 0)       # single pixels must not be lost
        self.assertEqual(a.cursor[0] - start, 50)

    def test_reconnects_from_memory_without_discovery(self):
        a, b = self.pair()
        self.assertEqual(b.config["last_hosts"]["aaa"], ["127.0.0.1", a.net.port])
        b.config["manual_hosts"] = []
        old = b.net.links["aaa"]
        old.close("test")
        self.assertTrue(wait_for(lambda: b.net.links.get("aaa") not in (None, old)))

    def test_stays_awake_only_while_connected_and_wakes_the_screen(self):
        a, b = self.pair()
        self.assertTrue(wait_for(lambda: a.platform.awake and b.platform.awake))
        self.cross(a)
        self.assertTrue(wait_for(lambda: b.platform.woken == 1))
        a.stop()
        self.engines.remove(a)
        self.assertTrue(wait_for(lambda: not b.platform.awake))

    def test_wrong_code_is_refused(self):
        a = self.make("aaa")
        self.make("bbb", code="ZZZZ-ZZZZ-ZZZZ-ZZZZ", peers=[a.net.port])
        time.sleep(3)
        self.assertEqual(a.net.links, {})
        self.assertIn("pairing code", a.net.status)


class UpdaterTests(unittest.TestCase):
    def test_check_and_ignore_update(self):
        asset_name = "DeskBridge-Windows.exe"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            updater, "expected_asset_name", return_value=asset_name
        ):
            config = Config(tmp)
            mgr = updater.UpdateManager(config, lambda: None)
            mgr._fetch_release = lambda: {
                "name": "DeskBridge v9.9.9",
                "body": "Performance improvements",
                "published_at": "2099-01-01T00:00:00Z",
                "assets": [{
                    "name": asset_name,
                    "size": 123456,
                    "browser_download_url": "https://example.com/asset",
                    "updated_at": "2099-01-01T00:00:00Z",
                }],
            }
            info = mgr.check_for_updates()
            self.assertTrue(info["available"])
            self.assertFalse(info["ignored"])
            self.assertEqual(info["assetName"], asset_name)
            self.assertEqual(info["releaseName"], "DeskBridge v9.9.9")

            ignored = mgr.ignore_update()
            self.assertTrue(ignored["ignored"])
            rechecked = mgr.check_for_updates()
            self.assertTrue(rechecked["available"])
            self.assertTrue(rechecked["ignored"])

            mgr._write_state(installedUpdatedAt="2099-01-01T00:00:00Z")
            up_to_date = mgr.check_for_updates()
            self.assertFalse(up_to_date["available"])


if __name__ == "__main__":
    unittest.main()
