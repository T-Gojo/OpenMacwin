"""Verification tests for cross-platform Primary selection, controllers,
injectors, multi-monitor discovery, and live TCP Primary handoff.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from macwinshare.clipboard import ClipItem
from macwinshare.config import Config
from macwinshare.discovery import Peer
from macwinshare.inputshare import displays, events, keymap
from macwinshare.inputshare.linux_injector import LinuxInjector, to_x11_keysym
from macwinshare.inputshare.mac_injector import (
    MacInjector,
    clamp_to_display,
    modifier_flags_for,
)
from macwinshare.inputshare.win_controller import (
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEWHEEL,
    WindowsController,
)
from macwinshare.node import Node
from macwinshare.util import current_platform

SECRET = "ABCDE-FGHIJ-KLMNO-PQRST"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.04)
    return False


class FakeClipboard:
    name = "fake"

    def __init__(self) -> None:
        self.item: ClipItem | None = None
        self.counter = 0

    def change_counter(self) -> int:
        return self.counter

    def read(self) -> ClipItem | None:
        return self.item

    def write(self, item: ClipItem) -> None:
        self.item = item
        self.counter += 1


class FakeQuartz:
    kCGHIDEventTap = 0
    kCGEventMouseMoved = 5
    kCGEventLeftMouseDown = 1
    kCGEventLeftMouseUp = 2
    kCGEventRightMouseDown = 3
    kCGEventRightMouseUp = 4
    kCGEventOtherMouseDown = 25
    kCGEventOtherMouseUp = 26
    kCGEventLeftMouseDragged = 6
    kCGEventRightMouseDragged = 7
    kCGEventOtherMouseDragged = 27
    kCGMouseButtonLeft = 0
    kCGMouseButtonRight = 1
    kCGMouseButtonCenter = 2
    kCGScrollEventUnitLine = 1

    def __init__(self) -> None:
        self.posted: list[dict] = []

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, _did):
        class _Origin:
            x = 0
            y = 0

        class _Size:
            width = 1512
            height = 982

        class _Rect:
            origin = _Origin()
            size = _Size()

        return _Rect()

    def CGEventCreateMouseEvent(self, _src, etype, pos, btn):
        return {"kind": "mouse", "etype": etype, "pos": pos, "btn": btn}

    def CGEventCreateKeyboardEvent(self, _src, kc, down):
        return {"kind": "key", "kc": kc, "down": down, "flags": 0}

    def CGEventCreateScrollWheelEvent(self, _src, unit, count, dy, dx):
        return {"kind": "scroll", "unit": unit, "count": count, "dy": dy, "dx": dx}

    def CGEventSetFlags(self, ev, flags):
        ev["flags"] = flags

    def CGEventPost(self, _tap, ev):
        self.posted.append(ev)


class TestReverseKeymap(unittest.TestCase):
    def test_letters_and_digits_round_trip(self):
        for vk in range(0x41, 0x5B):  # A-Z
            mac_kc = keymap.to_mac_keycode(vk)
            self.assertIsNotNone(mac_kc, f"missing reverse mapping for VK {hex(vk)}")
            self.assertEqual(keymap.to_windows_vk(mac_kc), vk)
        for vk in range(0x30, 0x3A):  # 0-9
            mac_kc = keymap.to_mac_keycode(vk)
            self.assertIsNotNone(mac_kc)
            self.assertEqual(keymap.to_windows_vk(mac_kc), vk)

    def test_windows_ctrl_maps_to_canonical_command(self):
        self.assertEqual(keymap.to_mac_keycode(keymap.VK_LCONTROL), keymap.MAC_COMMAND)
        self.assertEqual(keymap.to_mac_keycode(keymap.VK_CONTROL), keymap.MAC_COMMAND)
        self.assertEqual(keymap.to_windows_vk(keymap.MAC_COMMAND), keymap.VK_LCONTROL)


class TestDisplays(unittest.TestCase):
    def test_parse_xrandr_output_orders_primary_first(self):
        sample = (
            "Screen 0: minimum 320 x 200, current 4480 x 1440\n"
            "HDMI-1 connected 1920x1080+2560+0 (normal left inverted right)\n"
            "DP-1 connected primary 2560x1440+0+0 (normal left inverted right)\n"
            "DP-2 disconnected (normal left inverted right)\n"
        )
        found = displays.parse_xrandr_output(sample)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0].name, "DP-1")
        self.assertTrue(found[0].primary)
        self.assertEqual((found[0].width, found[0].height), (2560, 1440))
        self.assertEqual(found[1].name, "HDMI-1")
        self.assertEqual((found[1].x, found[1].y), (2560, 0))

    def test_resolve_display_picks_explicit_or_primary(self):
        items = [
            displays.DisplayInfo("disp-1", "Built-in Display", 1512, 982, 0, 0, True),
            displays.DisplayInfo("disp-2", "External 4K", 3840, 2160, 1512, 0, False),
        ]
        self.assertEqual(displays.resolve_display("", items).id, "disp-1")
        self.assertEqual(displays.resolve_display("primary", items).id, "disp-1")
        self.assertEqual(displays.resolve_display("disp-2", items).id, "disp-2")
        self.assertEqual(displays.resolve_display("External 4K", items).id, "disp-2")
        self.assertEqual(displays.resolve_display("missing", items).id, "disp-1")

    def test_macos_live_display_enumeration(self):
        if current_platform() != "macos":
            self.skipTest("macOS host display check")
        found = displays.list_displays("macos")
        self.assertGreaterEqual(len(found), 1)
        self.assertTrue(any(d.primary for d in found))
        self.assertGreater(found[0].width, 0)
        self.assertGreater(found[0].height, 0)


class TestMacInjector(unittest.TestCase):
    def test_clamp_to_display_respects_secondary_origin(self):
        self.assertEqual(clamp_to_display(-10, 500, 1512, 0, 2560, 1440), (1512.0, 500.0))
        self.assertEqual(clamp_to_display(9999, 9999, 1512, 0, 2560, 1440), (4071.0, 1439.0))

    def test_modifier_flags_combine(self):
        flags = modifier_flags_for({keymap.MAC_COMMAND, keymap.MAC_SHIFT})
        self.assertEqual(flags, (1 << 20) | (1 << 17))

    def test_handle_events_and_release_all(self):
        fq = FakeQuartz()
        with mock.patch("macwinshare.inputshare.mac_injector.resolve_display", return_value=None):
            inj = MacInjector(_quartz=fq)
            inj.handle({"ev": events.ENTER, "x": 100, "y": 200})
            inj.handle({"ev": events.BUTTON, "b": events.BUTTON_LEFT, "d": True})
            inj.handle({"ev": events.MOVE, "x": 150, "y": 250})
            inj.handle({"ev": events.WHEEL, "dx": 0, "dy": -2})
            inj.handle({"ev": events.KEY, "k": keymap.MAC_COMMAND, "d": True})
            inj.handle({"ev": events.KEY, "k": 0x08, "d": True})  # Cmd+C
            inj.handle({"ev": events.ZOOM, "n": 1})
            inj.handle({"ev": events.LEAVE})

        self.assertEqual(inj._held_keys, set())
        self.assertEqual(inj._held_buttons, set())
        drag_events = [e for e in fq.posted if e["kind"] == "mouse" and e["etype"] == fq.kCGEventLeftMouseDragged]
        self.assertEqual(len(drag_events), 1)
        self.assertEqual(drag_events[0]["pos"], (150.0, 250.0))


class TestWindowsController(unittest.TestCase):
    def test_crosses_left_edge_and_forwards_input(self):
        sent = []
        edge_changes = []
        ctl = WindowsController(
            send=sent.append,
            edge="left",
            edge_push=10.0,
            corner_margin=40.0,
            gesture_gap=0.0,
            edges_provider=lambda: {"left": (1512, 982)},
            on_edge_change=edge_changes.append,
            _test_bounds=(0, 0, 1920, 1080),
        )
        # Push hard against left edge (x=0, y=500, dx=-20)
        swallowed = ctl.process_mouse_move(0, 500, dx=-20, dy=0)
        self.assertTrue(swallowed)
        self.assertTrue(ctl.active)
        self.assertEqual(edge_changes, ["left"])

        # Send mouse click, wheel, and Ctrl+C
        self.assertTrue(ctl.process_mouse_button(WM_LBUTTONDOWN))
        self.assertTrue(ctl.process_mouse_button(WM_LBUTTONUP))
        self.assertTrue(ctl.process_mouse_wheel(WM_MOUSEWHEEL, 120))
        self.assertTrue(ctl.process_key(keymap.VK_LCONTROL, True))
        self.assertTrue(ctl.process_key(0x43, True))  # 'C'
        self.assertTrue(ctl.process_key(0x43, False))
        self.assertTrue(ctl.process_key(keymap.VK_LCONTROL, False))

        # Emergency release: Ctrl + Alt + Esc
        self.assertTrue(ctl.process_key(keymap.VK_LCONTROL, True))
        self.assertTrue(ctl.process_key(keymap.VK_LMENU, True))
        self.assertTrue(ctl.process_key(keymap.VK_ESCAPE, True))
        self.assertFalse(ctl.active)
        self.assertEqual(edge_changes[-1], None)

        # Drain queue and verify canonical events
        drained = []
        while not ctl._queue.empty():
            drained.append(ctl._queue.get_nowait())
        evs = [m.get("ev") for m in drained]
        self.assertEqual(evs[0], events.ENTER)
        self.assertIn(events.BUTTON, evs)
        self.assertIn(events.WHEEL, evs)
        self.assertIn(events.KEY, evs)
        self.assertEqual(evs[-1], events.LEAVE)

    def test_ignores_pointer_on_other_monitors(self):
        ctl = WindowsController(
            send=lambda _m: None,
            edge="left",
            edge_push=5.0,
            corner_margin=0.0,
            gesture_gap=0.0,
            _test_bounds=(1920, 0, 2560, 1440),
        )
        # Pointer at x=0 belongs to monitor 1, outside selected monitor 2 (1920..4480)
        self.assertFalse(ctl.process_mouse_move(0, 500, dx=-20, dy=0))
        self.assertFalse(ctl.active)


class TestLinuxInjector(unittest.TestCase):
    def test_xdotool_commands_for_all_events(self):
        cmds: list[list[str]] = []
        with mock.patch("macwinshare.inputshare.linux_injector.resolve_display", return_value=None):
            inj = LinuxInjector(_runner=cmds.append)
            inj.handle({"ev": events.ENTER, "x": 50, "y": 60})
            inj.handle({"ev": events.BUTTON, "b": events.BUTTON_RIGHT, "d": True})
            inj.handle({"ev": events.KEY, "k": 0x00, "d": True})  # 'a'
            inj.handle({"ev": events.WHEEL, "dx": 0, "dy": -2})
            inj.handle({"ev": events.PASTE})
            inj.handle({"ev": events.LEAVE})

        self.assertEqual(to_x11_keysym(0x00), "a")
        self.assertIn(["mousemove", "--sync", "50", "60"], cmds)
        self.assertIn(["mousedown", "3"], cmds)
        self.assertIn(["keydown", "a"], cmds)
        self.assertIn(["click", "--repeat", "2", "5"], cmds)
        self.assertIn(["key", "--clearmodifiers", "ctrl+v"], cmds)
        self.assertIn(["keyup", "a"], cmds)
        self.assertIn(["mouseup", "3"], cmds)


class _DummyController:
    def __init__(self, send=None, **_kwargs):
        self.send = send
        self.active = False
        self.edge = "left"
        self.remote_size = (1920, 1080)
        self.display = ""
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def set_remote_size(self, w, h):
        self.remote_size = (w, h)

    def set_edge(self, edge):
        self.edge = edge

    def set_display(self, display_id):
        self.display = display_id

    def _enqueue(self, _msg):
        pass

    def _release(self):
        self.active = False


class _RecordingInjector:
    def __init__(self, size=(1600, 900)):
        self._size = size
        self.received: list[dict] = []
        self.display = ""

    def screen_size(self):
        return self._size

    def set_display(self, display_id):
        self.display = display_id
        return self._size

    def handle(self, header: dict):
        self.received.append(dict(header))

    def release_all(self):
        pass


class TestPrimaryDeviceHandoffEndToEnd(unittest.TestCase):
    """Live encrypted two-node TCP test verifying Primary switching in both directions."""

    def test_switch_primary_from_node_a_to_node_b_and_back(self):
        port_a, port_b = free_port(), free_port()
        cfg_a = Config(
            device_id="dev-a",
            device_name="Workstation-A",
            secret=SECRET,
            tcp_port=port_a,
            udp_port=free_port(),
            peers=[f"127.0.0.1:{port_b}"],
            poll_interval=0.05,
            input_share_enabled=True,
            input_accept=False,
        )
        cfg_b = Config(
            device_id="dev-b",
            device_name="Workstation-B",
            secret=SECRET,
            tcp_port=port_b,
            udp_port=free_port(),
            peers=[f"127.0.0.1:{port_a}"],
            poll_interval=0.05,
            input_share_enabled=False,
            input_accept=True,
        )
        inj_a = _RecordingInjector((1512, 982))
        inj_b = _RecordingInjector((2560, 1440))

        def fake_get_injector(*_args, **_kwargs):
            # Differentiate by currently starting thread / caller
            return inj_b if node_b.injector is None else inj_a

        node_a = Node(cfg_a, backend=FakeClipboard())
        node_b = Node(cfg_b, backend=FakeClipboard())
        self.addCleanup(node_a.shutdown)
        self.addCleanup(node_b.shutdown)

        with (
            mock.patch("macwinshare.inputshare.get_controller", side_effect=lambda **kw: _DummyController(**kw)),
            mock.patch("macwinshare.inputshare.get_injector", side_effect=fake_get_injector),
        ):
            def _port_open(port: int) -> bool:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        return True
                except OSError:
                    return False

            threading.Thread(target=node_b.run, daemon=True).start()
            self.assertTrue(wait_for(lambda: node_b.injector is not None and _port_open(port_b), 5))
            threading.Thread(target=node_a.run, daemon=True).start()
            self.assertTrue(wait_for(lambda: node_a.controller is not None and _port_open(port_a), 5))

            # Connect both peers directly using their real IDs.
            node_a._on_peer_found(Peer("dev-b", "Workstation-B", "windows", "127.0.0.1", port_b))
            node_b._on_peer_found(Peer("dev-a", "Workstation-A", "macos", "127.0.0.1", port_a))

            self.assertTrue(
                wait_for(lambda: "dev-b" in node_a._peer_screens and node_b._live_connections(), 8),
                "initial pairing did not settle",
            )

            # 1. Switch Primary from Node A -> Node B!
            node_a.set_primary_device("dev-b", notify_peers=True)
            self.assertFalse(node_a.cfg.input_share_enabled)
            self.assertEqual(node_a.cfg.primary_device, "dev-b")
            self.assertIsNotNone(node_a.injector)

            # Wait for Node B to receive PRIMARY + refreshed HELLO with Node A's screen
            self.assertTrue(
                wait_for(
                    lambda: node_b.cfg.input_share_enabled
                    and node_b.controller is not None
                    and "dev-a" in node_b._peer_screens,
                    8,
                ),
                "Node B never promoted to Primary or learned Node A screen",
            )
            self.assertEqual(node_b.cfg.primary_device, "dev-b")

            # 2. Prove Node B can now send real INPUT events to Node A!
            node_b._send_input(events.move(320, 240))
            node_b._send_input(events.key(0x00, True))
            self.assertTrue(
                wait_for(lambda: len(inj_a.received) >= 2, 5),
                "Node A injector did not receive forwarded input from new Primary Node B",
            )
            self.assertEqual(inj_a.received[0]["ev"], events.MOVE)
            self.assertEqual((inj_a.received[0]["x"], inj_a.received[0]["y"]), (320, 240))
            self.assertEqual(inj_a.received[1]["ev"], events.KEY)

            # 3. Hand Primary back to Node A from Node B!
            node_b.set_primary_device("dev-a", notify_peers=True)
            self.assertFalse(node_b.cfg.input_share_enabled)
            self.assertTrue(
                wait_for(lambda: node_a.cfg.input_share_enabled and node_a.cfg.primary_device == "dev-a", 8),
                "Node A did not reclaim Primary",
            )


class TestRequestsApplyPrimaryAndDisplay(unittest.TestCase):
    def test_apply_requests_updates_primary_and_input_display(self):
        tmp = tempfile.TemporaryDirectory(prefix="mws-primary-req-")
        self.addCleanup(tmp.cleanup)
        prev = os.environ.get("MACWINSHARE_HOME")
        os.environ["MACWINSHARE_HOME"] = tmp.name

        def restore_env():
            if prev is None:
                os.environ.pop("MACWINSHARE_HOME", None)
            else:
                os.environ["MACWINSHARE_HOME"] = prev

        self.addCleanup(restore_env)

        cfg = Config(device_id="local-1", device_name="Studio", secret=SECRET)
        n = Node(cfg, backend=FakeClipboard())
        n.controller = _DummyController()
        n.injector = _RecordingInjector()

        req_path = Path(tmp.name) / "requests.json"
        req_path.write_text(
            json.dumps({"primary_device": "peer-win-1", "input_display": "display-2"}),
            encoding="utf-8",
        )
        changed = n.apply_requests()
        self.assertTrue(changed)
        self.assertEqual(n.cfg.primary_device, "peer-win-1")
        self.assertFalse(n.cfg.input_share_enabled)
        self.assertEqual(n.cfg.input_display, "display-2")
        self.assertEqual(n.controller.display, "display-2")
        self.assertEqual(n.injector.display, "display-2")

        snap = n.status_snapshot()
        self.assertEqual(snap["device_id"], "local-1")
        self.assertEqual(snap["platform"], current_platform())
        self.assertEqual(snap["primary_device"], "peer-win-1")
        self.assertIn("displays", snap)
        self.assertEqual(snap["input"]["display"], "display-2")


if __name__ == "__main__":
    unittest.main(verbosity=2)
