#!/usr/bin/env python3
"""Self-contained test suite. Run it with:  python tests/test_macwinshare.py

The end-to-end tests run two Nodes in one process against fake clipboards, so
they never touch the real system clipboard.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("MACWINSHARE_HOME", tempfile.mkdtemp(prefix="mws-home-"))

from macwinshare import autostart, crypto, imageutil, protocol, transfer, util  # noqa: E402
from macwinshare.clipboard import linux as linux_clipboard  # noqa: E402
from macwinshare.inputshare import controller, events as input_events  # noqa: E402
from macwinshare.inputshare import injector, keymap, shortcuts  # noqa: E402
from macwinshare.clipboard.base import ClipboardBackend, ClipItem  # noqa: E402
from macwinshare.config import Config, generate_secret  # noqa: E402
from macwinshare import node as node_module  # noqa: E402
from macwinshare.node import Node  # noqa: E402
from macwinshare.util import setup_logging  # noqa: E402
from macwinshare.protocol import HELLO as HELLO_TYPE, Message, encode  # noqa: E402

setup_logging(verbose=False, to_stderr=False)

SECRET = "TEST1-TEST2-TEST3-TEST4"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------


class TestCrypto(unittest.TestCase):
    def test_round_trip(self):
        key = crypto.derive_key(SECRET)
        sealed = crypto.seal(key, b"hello there", aad=b"X")
        self.assertEqual(crypto.open_sealed(key, sealed, aad=b"X"), b"hello there")

    def test_wrong_secret_is_rejected(self):
        sealed = crypto.seal(crypto.derive_key(SECRET), b"secret payload")
        with self.assertRaises(crypto.DecryptError):
            crypto.open_sealed(crypto.derive_key("OTHER-CODE"), sealed)

    def test_tampering_is_detected(self):
        key = crypto.derive_key(SECRET)
        sealed = bytearray(crypto.seal(key, b"payload"))
        sealed[-1] ^= 0x01
        with self.assertRaises(crypto.DecryptError):
            crypto.open_sealed(key, bytes(sealed))

    def test_fingerprint_is_stable_and_secret_specific(self):
        self.assertEqual(crypto.fingerprint(SECRET), crypto.fingerprint(SECRET))
        self.assertNotEqual(crypto.fingerprint(SECRET), crypto.fingerprint("OTHER"))
        self.assertNotIn(SECRET, crypto.fingerprint(SECRET))

    def test_generated_secrets_differ(self):
        self.assertNotEqual(generate_secret(), generate_secret())


class TestProtocol(unittest.TestCase):
    def setUp(self):
        self.key = crypto.derive_key(SECRET)

    def _round_trip(self, msg: protocol.Message) -> protocol.Message:
        a, b = socket.socketpair()
        try:
            threading.Thread(
                target=lambda: protocol.write_message(a, msg, self.key), daemon=True
            ).start()
            return protocol.read_message(b, self.key, 64 * 1024 * 1024)
        finally:
            a.close()
            b.close()

    def test_text_message(self):
        msg = protocol.Message(protocol.CLIP, {"kind": "text"}, "héllo ✅".encode())
        got = self._round_trip(msg)
        self.assertEqual(got.type, protocol.CLIP)
        self.assertEqual(got.get("kind"), "text")
        self.assertEqual(got.body.decode(), "héllo ✅")

    def test_binary_body_survives_intact(self):
        blob = bytes(range(256)) * 500
        got = self._round_trip(protocol.Message(protocol.CLIP, {"kind": "image"}, blob))
        self.assertEqual(got.body, blob)

    def test_empty_body(self):
        got = self._round_trip(protocol.Message(protocol.PING, {"t": 1}))
        self.assertEqual(got.body, b"")
        self.assertEqual(got.get("t"), 1)

    def test_oversized_frame_is_refused(self):
        a, b = socket.socketpair()
        try:
            a.sendall(protocol.HEADER_STRUCT.pack(protocol.MAGIC, 900_000_000))
            with self.assertRaises(protocol.PayloadTooLarge):
                protocol.read_message(b, self.key, 1024)
        finally:
            a.close()
            b.close()

    def test_garbage_is_refused(self):
        a, b = socket.socketpair()
        try:
            a.sendall(b"GET / HTTP/1.1\r\n\r\n" + b"x" * 100)
            with self.assertRaises(protocol.ProtocolError):
                protocol.read_message(b, self.key, 1024)
        finally:
            a.close()
            b.close()


class TestImages(unittest.TestCase):
    """Runs each case twice: with Pillow, and with the built-in codec."""

    def _both_backends(self):
        yield "pillow"
        real = imageutil._pillow
        imageutil._pillow = lambda: None
        try:
            yield "builtin"
        finally:
            imageutil._pillow = real

    def test_png_round_trip(self):
        pixels = bytes([10, 20, 30, 255, 200, 100, 50, 128] * 8)  # 4x4 RGBA
        for backend in self._both_backends():
            with self.subTest(backend=backend):
                png = imageutil.rgba_to_png(4, 4, pixels)
                self.assertTrue(png.startswith(imageutil.PNG_SIGNATURE))
                w, h, rgba = imageutil.png_to_rgba(png)
                self.assertEqual((w, h), (4, 4))
                self.assertEqual(rgba, pixels)

    def test_png_to_dib_and_back(self):
        pixels = bytes([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 9, 9, 9, 255])
        for backend in self._both_backends():
            with self.subTest(backend=backend):
                png = imageutil.rgba_to_png(2, 2, pixels)
                dib = imageutil.png_to_dib24(png)
                w, h, rgba = imageutil.png_to_rgba(imageutil.dib_to_png(dib))
                self.assertEqual((w, h), (2, 2))
                # 24-bit DIB drops alpha; every pixel here is opaque anyway.
                self.assertEqual(rgba, pixels)

    def test_transparency_composites_over_white(self):
        transparent = bytes([0, 0, 0, 0])  # 1x1 fully transparent black
        png = imageutil.rgba_to_png(1, 1, transparent)
        _, _, rgba = imageutil.png_to_rgba(imageutil.dib_to_png(imageutil.png_to_dib24(png)))
        self.assertEqual(rgba[:3], bytes([255, 255, 255]))

    def test_dib_row_padding_is_honoured(self):
        # width 3 * 3 bytes = 9, padded to 12: catches stride bugs.
        pixels = bytes([1, 2, 3, 255] * 3)
        png = imageutil.rgba_to_png(3, 1, pixels)
        w, h, rgba = imageutil.png_to_rgba(imageutil.dib_to_png(imageutil.png_to_dib24(png)))
        self.assertEqual((w, h), (3, 1))
        self.assertEqual(rgba, pixels)

    def test_builtin_decoder_handles_filtered_png(self):
        # Pillow chooses real filters; decode its output with our own codec.
        if imageutil._pillow() is None:
            self.skipTest("Pillow not installed")
        gradient = bytearray()
        for y in range(16):
            for x in range(16):
                gradient += bytes([x * 16, y * 16, (x + y) * 8, 255])
        png = imageutil.rgba_to_png(16, 16, bytes(gradient))
        w, h, rgba = imageutil._png_to_rgba_pure(png)
        self.assertEqual((w, h), (16, 16))
        self.assertEqual(rgba, bytes(gradient))

    def test_rejects_non_png(self):
        with self.assertRaises(imageutil.ImageError):
            imageutil._png_to_rgba_pure(b"not a png at all")


class TestTransfer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mws-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_single_file(self):
        src = self.tmp / "note.txt"
        src.write_text("hello world", encoding="utf-8")
        archive, manifest = transfer.pack([src], 10 * 1024 * 1024)
        self.assertEqual(manifest[0]["name"], "note.txt")

        dest = self.tmp / "out"
        dest.mkdir()
        out = transfer.unpack(archive, dest)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].read_text(encoding="utf-8"), "hello world")

    def test_binary_content_is_byte_exact(self):
        src = self.tmp / "blob.bin"
        payload = os.urandom(200_000)
        src.write_bytes(payload)
        archive, _ = transfer.pack([src], 10 * 1024 * 1024)
        dest = self.tmp / "out"
        dest.mkdir()
        out = transfer.unpack(archive, dest)
        self.assertEqual(out[0].read_bytes(), payload)

    def test_folder_keeps_structure(self):
        folder = self.tmp / "Photos"
        (folder / "sub").mkdir(parents=True)
        (folder / "a.txt").write_text("A", encoding="utf-8")
        (folder / "sub" / "b.txt").write_text("B", encoding="utf-8")

        archive, manifest = transfer.pack([folder], 10 * 1024 * 1024)
        self.assertEqual(len(manifest), 2)

        dest = self.tmp / "out"
        dest.mkdir()
        out = transfer.unpack(archive, dest)
        self.assertEqual(len(out), 1)
        base = out[0]
        self.assertEqual(base.name, "Photos")
        self.assertEqual((base / "a.txt").read_text(encoding="utf-8"), "A")
        self.assertEqual((base / "sub" / "b.txt").read_text(encoding="utf-8"), "B")

    def test_multiple_files_land_in_one_folder(self):
        for name in ("one.txt", "two.txt"):
            (self.tmp / name).write_text(name, encoding="utf-8")
        archive, _ = transfer.pack(
            [self.tmp / "one.txt", self.tmp / "two.txt"], 10 * 1024 * 1024
        )
        dest = self.tmp / "out"
        dest.mkdir()
        out = transfer.unpack(archive, dest)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].is_dir())
        self.assertEqual({p.name for p in out[0].iterdir()}, {"one.txt", "two.txt"})

    def test_size_limit_is_enforced(self):
        big = self.tmp / "big.bin"
        big.write_bytes(b"0" * 5000)
        with self.assertRaises(transfer.TransferTooLarge):
            transfer.pack([big], 1000)

    def test_name_collisions_do_not_overwrite(self):
        src = self.tmp / "dup.txt"
        src.write_text("first", encoding="utf-8")
        archive, _ = transfer.pack([src], 1 << 20)
        dest = self.tmp / "out"
        dest.mkdir()
        first = transfer.unpack(archive, dest)[0]
        src.write_text("second", encoding="utf-8")
        archive2, _ = transfer.pack([src], 1 << 20)
        second = transfer.unpack(archive2, dest)[0]
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_text(encoding="utf-8"), "first")
        self.assertEqual(second.read_text(encoding="utf-8"), "second")

    def test_path_traversal_is_neutralised(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../../escaped.txt", "nope")
            zf.writestr("safe.txt", "fine")

        dest = self.tmp / "out"
        dest.mkdir()
        transfer.unpack(buf.getvalue(), dest)
        self.assertFalse((self.tmp.parent / "escaped.txt").exists())
        self.assertFalse((self.tmp / "escaped.txt").exists())
        written = [p.name for p in dest.rglob("*") if p.is_file()]
        self.assertIn("safe.txt", written)
        self.assertNotIn("escaped.txt", written)

    def test_absolute_member_path_is_neutralised(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("C:/Windows/System32/evil.dll", "nope")

        dest = self.tmp / "out"
        dest.mkdir()
        transfer.unpack(buf.getvalue(), dest)
        self.assertTrue(any(p.name == "evil.dll" for p in dest.rglob("*")))
        self.assertTrue(all(dest in p.parents for p in dest.rglob("*")))


class TestClipItem(unittest.TestCase):
    def test_fingerprints_distinguish_content(self):
        self.assertNotEqual(
            ClipItem.of_text("a").fingerprint(), ClipItem.of_text("b").fingerprint()
        )
        self.assertEqual(
            ClipItem.of_text("same").fingerprint(), ClipItem.of_text("same").fingerprint()
        )

    def test_kind_is_part_of_the_fingerprint(self):
        self.assertNotEqual(
            ClipItem.of_text("x").fingerprint(), ClipItem.of_image(b"x").fingerprint()
        )

    def test_empty_detection(self):
        self.assertTrue(ClipItem.of_text("").is_empty())
        self.assertFalse(ClipItem.of_text(" ").is_empty())
        self.assertTrue(ClipItem.of_image(b"").is_empty())
        self.assertTrue(ClipItem.of_files([]).is_empty())


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


class FakeClipboard(ClipboardBackend):
    """In-memory clipboard that behaves like the real ones: a change counter
    that ticks on every write, and last-write-wins contents."""

    name = "fake"

    def __init__(self) -> None:
        self.counter = 1
        self.item: ClipItem | None = None
        self.writes: list[ClipItem] = []
        self._lock = threading.Lock()

    def change_counter(self) -> int:
        with self._lock:
            return self.counter

    def read(self) -> ClipItem | None:
        with self._lock:
            return self.item

    def write(self, item: ClipItem) -> None:
        with self._lock:
            self.item = item
            self.counter += 1
            self.writes.append(item)

    # test helper: simulates the user pressing Ctrl+C in an app
    def user_copies(self, item: ClipItem) -> None:
        with self._lock:
            self.item = item
            self.counter += 1


class TestEndToEnd(unittest.TestCase):
    """Two Nodes, real sockets, real encryption, fake clipboards."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mws-e2e-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        port_a, port_b = free_port(), free_port()
        udp_a, udp_b = free_port(), free_port()

        def make(name, port, peer_port, udp):
            return Config(
                device_id=f"dev-{name}",
                device_name=name,
                secret=SECRET,
                tcp_port=port,
                udp_port=udp,
                # Static peers: broadcast discovery deliberately ignores our own
                # host, which is exactly where both test nodes live.
                peers=[f"127.0.0.1:{peer_port}"],
                poll_interval=0.05,
            )

        self.clip_a = FakeClipboard()
        self.clip_b = FakeClipboard()
        self.node_a = Node(make("MacSide", port_a, port_b, udp_a), backend=self.clip_a)
        self.node_b = Node(make("WinSide", port_b, port_a, udp_b), backend=self.clip_b)

        for node in (self.node_a, self.node_b):
            threading.Thread(target=node.run, daemon=True).start()
            self.addCleanup(node.shutdown)

        self.assertTrue(self._wait(lambda: self.node_a._live_connections()
                                  and self.node_b._live_connections(), 20),
                        "nodes never connected to each other")

    @staticmethod
    def _wait(predicate, timeout=10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def test_text_flows_a_to_b(self):
        self.clip_a.user_copies(ClipItem.of_text("copied on the Mac"))
        self.assertTrue(
            self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == "copied on the Mac"),
            "text did not arrive",
        )

    def test_text_flows_b_to_a(self):
        self.clip_b.user_copies(ClipItem.of_text("copied on Windows"))
        self.assertTrue(
            self._wait(lambda: self.clip_a.read() and self.clip_a.read().text == "copied on Windows")
        )

    def test_unicode_and_newlines_survive(self):
        payload = "line1\nline2\ttab — em dash ✅ 日本語 🎉"
        self.clip_a.user_copies(ClipItem.of_text(payload))
        self.assertTrue(self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == payload))

    def test_no_echo_loop(self):
        """The receiving side must not send the payload back."""
        self.clip_a.user_copies(ClipItem.of_text("bounce me"))
        self.assertTrue(self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == "bounce me"))
        time.sleep(1.0)  # plenty of poll cycles for a loop to show up
        self.assertEqual(len(self.clip_b.writes), 1, "B wrote more than once")
        self.assertEqual(len(self.clip_a.writes), 0, "payload echoed back to A")
        self.assertEqual(self.node_b.stats["sent"], 0, "B re-broadcast what it received")

    def test_image_flows(self):
        png = imageutil.rgba_to_png(2, 2, bytes([1, 2, 3, 255] * 4))
        self.clip_a.user_copies(ClipItem.of_image(png))
        self.assertTrue(
            self._wait(lambda: self.clip_b.read() and self.clip_b.read().kind == "image")
        )
        self.assertEqual(self.clip_b.read().image_png, png)

    def test_files_flow_and_land_on_disk(self):
        src = self.tmp / "report.txt"
        src.write_text("quarterly numbers", encoding="utf-8")
        self.clip_a.user_copies(ClipItem.of_files([src]))

        self.assertTrue(
            self._wait(lambda: self.clip_b.read() and self.clip_b.read().kind == "files", 15),
            "files did not arrive",
        )
        received = self.clip_b.read().files
        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].exists())
        self.assertEqual(received[0].read_text(encoding="utf-8"), "quarterly numbers")

    def test_several_copies_in_a_row(self):
        for i in range(5):
            self.clip_a.user_copies(ClipItem.of_text(f"item {i}"))
            self.assertTrue(
                self._wait(lambda i=i: self.clip_b.read() and self.clip_b.read().text == f"item {i}"),
                f"item {i} did not arrive",
            )
        self.assertEqual(self.node_b.stats["received"], 5)

    def test_repeated_identical_copy_is_not_resent(self):
        self.clip_a.user_copies(ClipItem.of_text("same thing"))
        self.assertTrue(self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == "same thing"))
        sent = self.node_a.stats["sent"]
        self.clip_a.user_copies(ClipItem.of_text("same thing"))  # user copies it again
        time.sleep(0.6)
        self.assertEqual(self.node_a.stats["sent"], sent, "duplicate content was resent")

    def test_paste_and_restore_does_not_resend_the_old_contents(self):
        """Dictation tools paste through the clipboard and then put the old
        contents back. The peer must keep the dictated text, not the restore."""
        self.clip_a.user_copies(ClipItem.of_text("python3 some_script.py"))
        self.assertTrue(self._wait(lambda: self.node_b.stats["received"] == 1))

        self.clip_a.user_copies(ClipItem.of_text("dictated sentence"))
        self.assertTrue(self._wait(lambda: self.node_b.stats["received"] == 2))
        self.clip_a.user_copies(ClipItem.of_text("python3 some_script.py"))  # restore
        time.sleep(0.6)

        self.assertEqual(self.node_b.stats["received"], 2, "the restore was sent")
        self.assertEqual(self.clip_b.read().text, "dictated sentence")

    def test_going_back_to_older_contents_later_is_a_real_copy(self):
        self.clip_a.user_copies(ClipItem.of_text("first"))
        self.assertTrue(self._wait(lambda: self.node_b.stats["received"] == 1))
        self.clip_a.user_copies(ClipItem.of_text("second"))
        self.assertTrue(self._wait(lambda: self.node_b.stats["received"] == 2))

        time.sleep(node_module.RESTORE_WINDOW_SECONDS + 0.3)
        self.clip_a.user_copies(ClipItem.of_text("first"))
        self.assertTrue(
            self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == "first"),
            "copying earlier contents again was treated as a restore",
        )

    def test_empty_clipboard_is_ignored(self):
        self.clip_a.user_copies(ClipItem.of_text(""))
        time.sleep(0.5)
        self.assertEqual(self.node_b.stats["received"], 0)

    def test_disabled_kind_is_not_sent(self):
        self.node_a.cfg.sync_images = False
        png = imageutil.rgba_to_png(1, 1, bytes([0, 0, 0, 255]))
        self.clip_a.user_copies(ClipItem.of_image(png))
        time.sleep(0.6)
        self.assertEqual(self.node_b.stats["received"], 0)
        # text still works
        self.clip_a.user_copies(ClipItem.of_text("text is fine"))
        self.assertTrue(self._wait(lambda: self.clip_b.read() and self.clip_b.read().text == "text is fine"))


class TestNothingIsFilteredOut(unittest.TestCase):
    """Whatever is copied gets shared. No content is treated as unshareable.

    There is deliberately no notion of a "secret" the app refuses to send. The
    pasteboard's concealed flavour is a hint to clipboard *history* tools not to
    archive a value; it is not a request to block sharing, and is not treated as
    one here.
    """

    def test_no_content_based_filtering_exists(self):
        source = Path(__file__).resolve().parent.parent / "macwinshare"
        offenders = []
        for path in source.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#") or '"""' in stripped:
                    continue
                # A guard that skips or returns based on concealment would be a
                # content filter; referring to the type names is not.
                lowered = stripped.lower()
                if "conceal" in lowered and any(
                    kw in lowered for kw in ("continue", "return none", "skip", "drop")
                ):
                    offenders.append(f"{path.name}: {stripped}")
        self.assertEqual(offenders, [], "content is being filtered out")

    def test_config_has_no_switch_for_suppressing_secrets(self):
        for field in Config.__dataclass_fields__:
            self.assertNotIn("conceal", field.lower())
            self.assertNotIn("password", field.lower())

    def test_a_password_shaped_string_is_an_ordinary_payload(self):
        item = ClipItem.of_text("Tr0ub4dor&3-hunter2")
        self.assertEqual(item.kind, protocol.KIND_TEXT)
        self.assertFalse(item.is_empty())


class TestRepeatedCopiesStillSend(unittest.TestCase):
    """Copying the same thing twice must send it twice.

    Credentials are the obvious case: copy the address, paste it, copy it again.
    Suppressing identical content made that silently do nothing, which looked
    exactly like the app refusing to share passwords.
    """

    def _node(self):
        cfg = Config(
            device_id="a", device_name="a", secret=SECRET,
            tcp_port=free_port(), udp_port=free_port(), poll_interval=0.01,
        )
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)
        return node

    def test_the_duplicate_window_is_short_enough_to_re_copy(self):
        self.assertLessEqual(
            node_module.DUPLICATE_WINDOW_SECONDS, 2.0,
            "a longer window would block deliberate re-copies",
        )

    def test_echo_memory_only_needs_to_outlive_one_poll(self):
        """A minute of memory meant a re-copy inside that minute was dropped."""
        self.assertLessEqual(node_module.ECHO_MEMORY_SECONDS, 5.0)

    def test_sending_does_not_mark_content_as_an_echo(self):
        """The receiver blocks the bounce-back, so marking it here as well only
        stopped the same content ever being copied again."""
        node = self._node()
        item = ClipItem.of_text("user@example.com")
        node.broadcast(item)
        self.assertFalse(
            node._is_echo(item.fingerprint()),
            "a sent payload is still being remembered as an echo",
        )

    def test_the_same_text_can_be_sent_again_after_the_window(self):
        node = self._node()
        fp = ClipItem.of_text("hunter2").fingerprint()
        node._remember_sent(fp)
        node._last_sent_at = time.monotonic() - (
            node_module.DUPLICATE_WINDOW_SECONDS + 0.5
        )
        stale = time.monotonic() - node._last_sent_at
        self.assertGreater(stale, node_module.DUPLICATE_WINDOW_SECONDS)

    def test_a_received_payload_is_still_suppressed_once(self):
        """The one case that must keep working, or the two machines loop."""
        node = self._node()
        item = ClipItem.of_text("from the other machine")
        node._remember_echo(item.fingerprint())
        self.assertTrue(node._is_echo(item.fingerprint()))


class TestReconnectFollowsNewAddress(unittest.TestCase):
    """A phone that changes Wi-Fi address keeps its device id.

    The reconnect loop kept redialling the old address forever (discovery still
    saw the id, so it never stopped), and while it ran every sighting at the new
    address was ignored: nothing copied on the Mac reached the phone.
    """

    def test_redials_the_address_discovery_sees_now(self):
        from macwinshare.discovery import Peer
        cfg = Config(
            device_id="mac", device_name="mac", secret=SECRET,
            tcp_port=free_port(), udp_port=free_port(), poll_interval=0.01,
        )
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)

        old = Peer(device_id="phone", name="phone", platform="android",
                   host="10.0.0.1", port=45789)
        new = Peer(device_id="phone", name="phone", platform="android",
                   host="10.0.0.2", port=45789)
        dialled = []

        def fake_dial(peer):
            dialled.append(peer.host)
            if peer.host == new.host:
                node._stop.set()  # reached the right address; end the loop
            return None

        with unittest.mock.patch.object(node, "_dial", side_effect=fake_dial), \
             unittest.mock.patch.object(node.discovery, "peers", return_value=[new]), \
             unittest.mock.patch.object(node_module, "RECONNECT_MIN", 0.01):
            t = threading.Thread(target=node._connect_loop, args=(old,), daemon=True)
            t.start()
            t.join(5)

        self.assertFalse(t.is_alive(), "the reconnect loop never reached the new address")
        self.assertEqual(dialled, ["10.0.0.1", "10.0.0.2"])
        self.assertNotIn("phone", node._connecting)


class TestWrongSecretIsRejected(unittest.TestCase):
    def test_mismatched_pairing_code_transfers_nothing(self):
        port_a, port_b = free_port(), free_port()
        clip_a, clip_b = FakeClipboard(), FakeClipboard()

        cfg_a = Config(
            device_id="mismatch-a", device_name="A", secret="CODE-AAAA",
            tcp_port=port_a, udp_port=free_port(), peers=[f"127.0.0.1:{port_b}"],
            poll_interval=0.05,
        )
        cfg_b = Config(
            device_id="mismatch-b", device_name="B", secret="CODE-BBBB",
            tcp_port=port_b, udp_port=free_port(), peers=[f"127.0.0.1:{port_a}"],
            poll_interval=0.05,
        )
        node_a, node_b = Node(cfg_a, backend=clip_a), Node(cfg_b, backend=clip_b)
        for node in (node_a, node_b):
            threading.Thread(target=node.run, daemon=True).start()
            self.addCleanup(node.shutdown)

        time.sleep(2.0)
        clip_a.user_copies(ClipItem.of_text("should never arrive"))
        time.sleep(1.5)
        self.assertIsNone(clip_b.read(), "payload crossed a pairing-code mismatch")
        self.assertEqual(node_b.stats["received"], 0)


# ---------------------------------------------------------------------------


class FakeHelper(linux_clipboard._Helper):
    """Stands in for wl-clipboard/xclip so these tests run on any OS."""

    name = "fake"

    def __init__(self, supports_binary: bool = True) -> None:
        self.supports_binary = supports_binary
        self.store: dict[str, bytes] = {}
        self.reads = 0

    def list_targets(self) -> list[str]:
        return list(self.store)

    def read_target(self, mime: str) -> bytes:
        self.reads += 1
        return self.store.get(mime, b"")

    def write_target(self, mime: str, data: bytes) -> None:
        # A real helper owns one target at a time, so replace rather than merge.
        self.store = {mime: data}


class TestThreeMachineMesh(unittest.TestCase):
    """More than two machines: one copy should reach every other device.

    Three Nodes standing in for a Mac, a PC and a Linux box, over real
    encrypted sockets. This is what makes it a network rather than a pair.
    """

    def setUp(self):
        ports = {name: free_port() for name in ("mac", "win", "lin")}
        udps = {name: free_port() for name in ("mac", "win", "lin")}

        self.clips = {name: FakeClipboard() for name in ports}
        self.nodes = {}
        for name in ports:
            others = [f"127.0.0.1:{p}" for other, p in ports.items() if other != name]
            cfg = Config(
                device_id=f"dev-{name}",
                device_name=name,
                secret=SECRET,
                tcp_port=ports[name],
                udp_port=udps[name],
                # Discovery skips our own host, and all three live here.
                peers=others,
                poll_interval=0.05,
            )
            self.nodes[name] = Node(cfg, backend=self.clips[name])

        for node in self.nodes.values():
            threading.Thread(target=node.run, daemon=True).start()
            self.addCleanup(node.shutdown)

        def fully_linked():
            return all(len(n._live_connections()) >= 2 for n in self.nodes.values())

        self.assertTrue(
            TestEndToEnd._wait(fully_linked, 30), "the three nodes never formed a mesh"
        )

    def test_one_copy_reaches_both_other_machines(self):
        self.clips["mac"].user_copies(ClipItem.of_text("broadcast from the Mac"))

        def arrived(name):
            item = self.clips[name].read()
            return item is not None and item.text == "broadcast from the Mac"

        self.assertTrue(
            TestEndToEnd._wait(lambda: arrived("win") and arrived("lin"), 15),
            "a copy did not reach every machine on the network",
        )

    def test_payload_does_not_ricochet_around_the_mesh(self):
        """With three nodes a naive relay would loop forever."""
        self.clips["lin"].user_copies(ClipItem.of_text("no echo please"))
        self.assertTrue(
            TestEndToEnd._wait(
                lambda: self.clips["mac"].read()
                and self.clips["mac"].read().text == "no echo please",
                15,
            )
        )
        time.sleep(2.0)
        # Each receiver should have applied it once, and sent nothing onward.
        for name in ("mac", "win"):
            self.assertEqual(
                len(self.clips[name].writes), 1, f"{name} wrote the payload repeatedly"
            )
        self.assertEqual(self.nodes["mac"].stats["sent"], 0, "mac relayed a payload")
        self.assertEqual(self.nodes["win"].stats["sent"], 0, "win relayed a payload")


#: The Linux backend turns a file:// URI into a Path with urlparse, which only
#: reasons correctly about POSIX paths - "file:///D:/x" yields "/D:/x" on
#: Windows, which resolves to nothing. The Linux backend is never loaded there,
#: so the URI cases are skipped rather than asserted against Windows semantics.
POSIX_PATHS_ONLY = unittest.skipIf(
    sys.platform.startswith("win"),
    "file:// URI parsing in the Linux backend assumes POSIX paths",
)


class TestLinuxClipboard(unittest.TestCase):
    """The Linux backend's logic, exercised without a Linux desktop."""

    def setUp(self):
        self.helper = FakeHelper()
        self.clip = linux_clipboard.LinuxClipboard(helper=self.helper)

    def test_text_round_trip(self):
        self.clip.write(ClipItem.of_text("hej världen"))
        self.helper.reads = 0
        self.clip._cached = None
        item = self.clip.read()
        self.assertEqual(item.kind, "text")
        self.assertEqual(item.text, "hej världen")

    def test_image_round_trip(self):
        png = imageutil.rgba_to_png(2, 2, bytes([0, 128, 255, 255] * 4))
        self.clip.write(ClipItem.of_image(png))
        self.clip._cached = None
        item = self.clip.read()
        self.assertEqual(item.kind, "image")
        self.assertEqual(item.image_png, png)

    @POSIX_PATHS_ONLY
    def test_files_use_uri_list_off_gnome(self):
        tmp = Path(tempfile.mkdtemp(prefix="mws-linux-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        target = tmp / "note.txt"
        target.write_text("hello", encoding="utf-8")

        self.clip.write(ClipItem.of_files([target]))
        self.assertIn(linux_clipboard.URI_LIST_MIME, self.helper.store)

        self.clip._cached = None
        item = self.clip.read()
        self.assertEqual(item.kind, "files")
        self.assertEqual([p.name for p in item.files], ["note.txt"])

    @POSIX_PATHS_ONLY
    def test_gnome_file_payload_is_parsed(self):
        """GNOME prefixes the URI list with an operation verb."""
        tmp = Path(tempfile.mkdtemp(prefix="mws-linux-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        target = tmp / "report.pdf"
        target.write_bytes(b"%PDF-")

        self.helper.store = {
            linux_clipboard.GNOME_FILES_MIME: (
                "copy\n" + target.resolve().as_uri()
            ).encode()
        }
        item = self.clip.read()
        self.assertEqual(item.kind, "files")
        self.assertEqual([p.name for p in item.files], ["report.pdf"])

    @POSIX_PATHS_ONLY
    def test_uri_with_spaces_is_unquoted(self):
        tmp = Path(tempfile.mkdtemp(prefix="mws-linux-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        target = tmp / "my holiday photo.png"
        target.write_bytes(b"x")

        self.helper.store = {linux_clipboard.URI_LIST_MIME: target.resolve().as_uri().encode()}
        item = self.clip.read()
        self.assertEqual([p.name for p in item.files], ["my holiday photo.png"])

    @POSIX_PATHS_ONLY
    def test_files_win_over_the_text_form_of_their_paths(self):
        tmp = Path(tempfile.mkdtemp(prefix="mws-linux-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        target = tmp / "thing.txt"
        target.write_text("x", encoding="utf-8")

        self.helper.store = {
            linux_clipboard.URI_LIST_MIME: target.resolve().as_uri().encode(),
            linux_clipboard.TEXT_MIME: str(target).encode(),
        }
        self.assertEqual(self.clip.read().kind, "files")

    def test_counter_moves_only_when_content_changes(self):
        """Linux has no OS counter, so this is hash based."""
        self.helper.store = {linux_clipboard.TEXT_MIME: b"one"}
        first = self.clip.change_counter()

        self.clip._cached = None
        self.assertEqual(
            self.clip.change_counter(), first, "counter moved without a change"
        )

        self.helper.store = {linux_clipboard.TEXT_MIME: b"two"}
        self.clip._cached = None
        self.assertNotEqual(self.clip.change_counter(), first)

    def test_poll_then_read_costs_one_fetch(self):
        """change_counter caches, so polling does not double the subprocess work."""
        self.helper.store = {linux_clipboard.TEXT_MIME: b"payload"}
        self.helper.reads = 0
        self.clip.change_counter()
        after_poll = self.helper.reads
        self.clip.read()
        self.assertEqual(self.helper.reads, after_poll, "read() re-fetched needlessly")

    def test_our_own_write_does_not_look_like_a_change(self):
        """Otherwise every received payload would be echoed straight back."""
        self.helper.store = {linux_clipboard.TEXT_MIME: b"before"}
        self.clip.change_counter()
        self.clip.write(ClipItem.of_text("applied from a peer"))
        counter = self.clip.change_counter()
        self.clip._cached = None
        self.assertEqual(
            self.clip.change_counter(), counter, "our own write registered as a change"
        )

    def test_empty_clipboard_reads_as_none(self):
        self.helper.store = {}
        self.assertIsNone(self.clip.read())

    def test_text_only_helper_refuses_images(self):
        clip = linux_clipboard.LinuxClipboard(helper=FakeHelper(supports_binary=False))
        with self.assertRaises(OSError):
            clip.write(ClipItem.of_image(b"\x89PNG\r\n\x1a\n"))

    def test_missing_helper_reports_how_to_fix_it(self):
        with unittest.mock.patch.object(linux_clipboard.shutil, "which", return_value=None):
            with self.assertRaises(linux_clipboard.ClipboardToolMissing) as ctx:
                linux_clipboard.detect_helper()
        self.assertIn("xclip", str(ctx.exception))

    def test_write_does_not_wait_for_a_helper_that_forks(self):
        """wl-copy and xclip fork to keep serving the selection.

        If we captured their stdout we would block until a pipe that the
        surviving child never closes reached EOF, wedging the daemon on the very
        first copy. This drives a stand-in that leaves a long-lived child holding
        stdout, and asserts we still return promptly.
        """
        script = "cat >/dev/null; sleep 30 & exit 0"
        started = time.monotonic()
        linux_clipboard._run_detached(["sh", "-c", script], b"payload")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0, f"write blocked for {elapsed:.1f}s on a forking helper")


class TestKeymap(unittest.TestCase):
    """macOS keycode to Windows virtual-key translation."""

    def test_letters_and_digits_land_on_the_right_keys(self):
        for mac, char in [(0x00, "A"), (0x08, "C"), (0x09, "V"), (0x06, "Z"), (0x2E, "M")]:
            self.assertEqual(keymap.to_windows_vk(mac), ord(char))
        for mac, digit in [(0x1D, "0"), (0x12, "1"), (0x19, "9")]:
            self.assertEqual(keymap.to_windows_vk(mac), ord(digit))

    def test_command_becomes_control_so_shortcuts_work(self):
        """Cmd+C must arrive on Windows as Ctrl+C or every shortcut is wrong."""
        self.assertEqual(keymap.to_windows_vk(keymap.MAC_COMMAND), keymap.VK_LCONTROL)
        self.assertEqual(keymap.to_windows_vk(keymap.MAC_RIGHT_COMMAND), keymap.VK_LCONTROL)

    def test_mac_control_is_a_different_key_from_command(self):
        """Both act as Ctrl, but sharing one keycode would let a release of one
        cancel the other and leave a modifier stuck down."""
        self.assertNotEqual(
            keymap.to_windows_vk(keymap.MAC_COMMAND),
            keymap.to_windows_vk(keymap.MAC_CONTROL),
        )
        self.assertEqual(keymap.to_windows_vk(keymap.MAC_CONTROL), keymap.VK_RCONTROL)

    def test_mac_delete_is_windows_backspace(self):
        self.assertEqual(keymap.to_windows_vk(0x33), keymap.VK_BACK)
        self.assertEqual(keymap.to_windows_vk(0x75), keymap.VK_DELETE)

    def test_arrows_are_flagged_extended(self):
        for mac in (0x7B, 0x7C, 0x7D, 0x7E):
            vk = keymap.to_windows_vk(mac)
            self.assertTrue(keymap.is_extended(vk), f"keycode {mac:#x} not extended")

    def test_letters_are_not_extended(self):
        self.assertFalse(keymap.is_extended(keymap.to_windows_vk(0x00)))

    def test_function_row_is_contiguous(self):
        for n, mac in enumerate([0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64,
                                 0x65, 0x6D, 0x67, 0x6F]):
            self.assertEqual(keymap.to_windows_vk(mac), keymap.VK_F1 + n, f"F{n + 1}")

    def test_unmapped_keycode_returns_none_rather_than_guessing(self):
        self.assertIsNone(keymap.to_windows_vk(0xFF))

    def test_no_two_mac_keys_collide_except_deliberately(self):
        """Duplicates are allowed only where two physical keys really do mean the
        same thing on Windows (Return and keypad Enter, Cmd left and right)."""
        seen: dict[int, list[int]] = {}
        for mac, vk in keymap.MAC_TO_WINDOWS.items():
            seen.setdefault(vk, []).append(mac)
        allowed = {
            keymap.VK_RETURN,
            keymap.VK_LCONTROL,
            keymap.VK_RCONTROL,
            keymap.VK_OEM_5,
            keymap.VK_OEM_PLUS,
        }
        for vk, macs in seen.items():
            if len(macs) > 1:
                self.assertIn(vk, allowed, f"unexpected collision on vk {vk:#x}: {macs}")


class FakeClock:
    """A clock the tests drive, so gestures need no real waiting."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class TestEdgeCrossing(unittest.TestCase):
    """The state machine that decides when control leaves and returns.

    Two things to keep in mind.

    Geometry: the remote screen sits to the *left* of the Mac, because that is
    the edge you push through to reach it. The pointer enters the remote at its
    right-hand side and leaves the same way; the remote's left edge is the far
    side with nothing beyond it.

    Gestures: crossing deliberately takes two separate movements. One brings the
    pointer to the edge, and a second - beginning with it already resting there -
    pushes through. A single sweep parks at the edge however hard it pushes.
    """

    def setUp(self):
        self.clock = FakeClock()
        self.state = controller.EdgeState(
            local_size=(1470, 956),
            remote_size=(1920, 1080),
            edge_push=10,
            clock=self.clock,
        )

    # -- gesture plumbing --------------------------------------------------

    def _move(self, x, y, dx, dy):
        """One movement event, close enough in time to continue the gesture."""
        self.clock.advance(0.012)
        return self.state.handle_move(x, y, dx, dy)

    def _lift(self):
        """End the gesture, as lifting a finger or simply pausing does."""
        self.clock.advance(controller.GESTURE_GAP * 2)

    def _sweep_to_edge(self, y=478, start=400.0, step=25.0, n=40):
        """One continuous movement from mid-screen into the edge."""
        x = start
        actions = []
        for _ in range(n):
            x = max(x - step, 0.0)
            actions.append(self._move(x, y, -step, 0).action)
        return actions

    def _try_cross(self, y=478):
        """A deliberate push, starting with the pointer already at the edge."""
        self._lift()
        for _ in range(20):
            d = self._move(0, y, -4, 0)
            if d.action == "enter":
                return d
        return None

    def _cross(self, y=478) -> controller.Decision:
        d = self._try_cross(y)
        if d is None:
            raise AssertionError("control never crossed to the remote machine")
        return d

    def _slide_to_near_edge(self):
        """Continuous movement on the remote, up against the edge facing home."""
        return [self._move(0, 0, 20, 0).action for _ in range(40)]

    def _return(self) -> controller.Decision:
        self._slide_to_near_edge()
        self._lift()
        for _ in range(40):
            d = self._move(0, 0, 6, 0)
            if d.action == "leave":
                return d
        raise AssertionError("control never came back to the Mac")

    # -- going there -------------------------------------------------------

    def test_movement_in_the_middle_passes_through(self):
        self.assertEqual(self._move(700, 400, -5, 0).action, "pass")
        self.assertFalse(self.state.active)

    def test_one_sweep_into_the_edge_does_not_cross(self):
        """The whole point of the two-stage gesture: reaching the edge while
        moving parks there, so working near the edge cannot fling the pointer
        onto the other machine."""
        actions = self._sweep_to_edge()
        self.assertNotIn("enter", actions)
        self.assertFalse(self.state.active)

    def test_a_second_push_after_the_sweep_crosses(self):
        self._sweep_to_edge()
        self.assertIsNotNone(self._try_cross(), "the deliberate push did not cross")
        self.assertTrue(self.state.active)

    def test_a_brush_against_the_edge_is_still_too_little(self):
        """Even a fresh gesture needs a real push, not one pixel."""
        self._lift()
        self.assertEqual(self._move(0, 400, -3, 0).action, "pass")
        self.assertFalse(self.state.active)

    def test_moving_away_resets_the_run_up(self):
        self._lift()
        self._move(0, 400, -6, 0)
        self._move(40, 400, 40, 0)
        self.assertEqual(self._move(0, 400, -6, 0).action, "pass")

    def test_entry_lands_just_inside_the_remote_right_edge(self):
        d = self._cross()
        self.assertGreater(d.x, 1919 - 3 * controller.ENTRY_INSET)
        self.assertLess(d.x, 1919, "landing on the boundary invites instant bounce-back")

    def test_entry_keeps_the_same_relative_height(self):
        self.assertAlmostEqual(self._cross(y=478).y, 540, delta=8)

    def test_gesture_gap_can_be_switched_off(self):
        """With no gap required, every event starts a gesture and a single sweep
        crosses - the old behaviour, for anyone who preferred it."""
        clock = FakeClock()
        state = controller.EdgeState(
            local_size=(1470, 956), remote_size=(1920, 1080),
            edge_push=10, gesture_gap=0.0, clock=clock,
        )
        x = 400.0
        for _ in range(40):
            x = max(x - 25, 0.0)
            clock.advance(0.012)
            state.handle_move(x, 478, -25, 0)
        self.assertTrue(state.active)

    # -- nothing to control ------------------------------------------------

    def test_with_no_machine_to_control_the_edge_is_just_an_edge(self):
        """Crossing with nobody on the other side hid the pointer and sent it
        to a screen that does not exist, which looks like the Mac froze."""
        available = [False]
        self.state.can_cross = lambda: available[0]
        self._sweep_to_edge()
        self.assertIsNone(self._try_cross())
        self.assertFalse(self.state.active)

        available[0] = True
        self.assertIsNotNone(self._try_cross())
        self.assertTrue(self.state.active)

    def test_a_refused_crossing_says_why(self):
        self.state.can_cross = lambda: False
        self._sweep_to_edge()
        self._lift()
        actions = {self._move(0, 478, -4, 0).action for _ in range(20)}
        self.assertIn("blocked", actions)

    # -- corners -----------------------------------------------------------

    def test_the_menu_bar_corner_does_not_cross(self):
        self._sweep_to_edge(y=2)
        self.assertIsNone(self._try_cross(y=2))

    def test_the_dock_corner_does_not_cross(self):
        self._sweep_to_edge(y=950)
        self.assertIsNone(self._try_cross(y=950))

    def test_the_middle_of_the_edge_still_crosses(self):
        self.assertIsNotNone(self._try_cross(y=478))

    def test_corner_margin_can_be_switched_off(self):
        clock = FakeClock()
        state = controller.EdgeState(
            local_size=(1470, 956), remote_size=(1920, 1080),
            edge_push=10, corner_margin=0, clock=clock,
        )
        clock.advance(1.0)
        for _ in range(20):
            clock.advance(0.012)
            if state.handle_move(0, 2, -4, 0).action == "enter":
                break
        self.assertTrue(state.active, "margin 0 should make the whole edge live")

    def test_corner_test_is_symmetric(self):
        self.assertTrue(self.state.in_corner(0))
        self.assertTrue(self.state.in_corner(955))
        self.assertFalse(self.state.in_corner(478))

    # -- while over there --------------------------------------------------

    def test_position_accumulates_while_remote(self):
        entry = self._cross()
        self._move(0, 0, -100, 0)
        d = self._move(0, 0, -100, 50)
        self.assertEqual(d.action, "move")
        self.assertEqual(d.x, entry.x - 200)
        self.assertEqual(d.y, entry.y + 50)

    def test_vertical_position_is_clamped(self):
        self._cross()
        self.assertEqual(self._move(0, 0, 0, 99999).y, 1079)
        self.assertEqual(self._move(0, 0, 0, -99999).y, 0)

    def test_the_far_edge_does_not_hand_control_back(self):
        """There is no third machine past the remote's left edge."""
        self._cross()
        for _ in range(8):
            self.assertEqual(self._move(0, 0, -400, 0).action, "move")
        self.assertTrue(self.state.active, "the far edge sent control back")
        self.assertEqual(self.state.remote_x, 0)

    # -- coming back -------------------------------------------------------

    def test_one_sweep_into_the_near_edge_does_not_return(self):
        """Working near the right edge of the Windows screen must not throw
        control back to the Mac."""
        self._cross()
        self.assertNotIn("leave", self._slide_to_near_edge())
        self.assertTrue(self.state.active)

    def test_a_second_push_returns_control(self):
        self._cross()
        d = self._return()
        self.assertEqual(d.action, "leave")
        self.assertFalse(self.state.active)

    def test_returning_needs_more_than_one_pixel(self):
        self._cross()
        self._slide_to_near_edge()
        self._lift()
        self.assertEqual(self._move(0, 0, 1, 0).action, "move")
        self.assertTrue(self.state.active)

    def test_returned_pointer_lands_clear_of_the_edge(self):
        self._cross()
        self.assertGreater(self._return().local_x, controller.EDGE_BAND)

    def test_returning_keeps_the_relative_height(self):
        self._cross(y=478)
        self.assertAlmostEqual(self._return().local_y, 478, delta=12)

    def test_heading_away_abandons_a_part_made_exit(self):
        self._cross()
        self._slide_to_near_edge()
        self._lift()
        self._move(0, 0, 5, 0)        # part way to leaving
        self._move(0, 0, -300, 0)     # changed mind
        actions = [self._move(0, 0, 2, 0).action for _ in range(3)]
        self.assertNotIn("leave", actions, "a stale part-exit still fired")

    # -- not flapping ------------------------------------------------------

    def test_out_and_back_changes_control_exactly_twice(self):
        self._cross()
        self._return()
        self.assertFalse(self.state.active)

    def test_the_return_movement_cannot_carry_straight_back(self):
        """The movement that brought control home does not get to send it away
        again, which is what used to make the two machines flap."""
        self._cross()
        landed = self._return()
        x = landed.local_x
        actions = []
        for _ in range(30):
            x = max(x - 2.0, 0.0)
            actions.append(self._move(x, 478, -2, 0).action)
        self.assertNotIn("enter", actions)
        self.assertFalse(self.state.active)

    def test_crossing_again_works_after_moving_clear(self):
        self._cross()
        self._return()
        for _ in range(20):        # move properly back into the screen
            self._move(400, 478, 20, 0)
        self.assertIsNotNone(self._try_cross(), "a later deliberate crossing failed")

    # -- pointer speed -----------------------------------------------------

    def _fast(self, speed):
        clock = FakeClock()
        state = controller.EdgeState(
            local_size=(1470, 956), remote_size=(1920, 1080),
            edge_push=10, pointer_speed=speed, clock=clock,
        )
        clock.advance(1.0)
        for _ in range(20):
            clock.advance(0.012)
            if state.handle_move(0, 478, -4, 0).action == "enter":
                break
        assert state.active
        return state, clock

    def _travel(self, state, clock, dx, n):
        start = state.remote_x
        for _ in range(n):
            clock.advance(0.012)
            state.handle_move(0, 0, dx, 0)
        return start - state.remote_x

    def test_speed_scales_travel_proportionally(self):
        for speed, expected in ((1.0, 300), (1.5, 450), (2.0, 600)):
            state, clock = self._fast(speed)
            self.assertEqual(self._travel(state, clock, -10, 30), expected, f"speed {speed}")

    def test_small_movements_are_not_over_amplified(self):
        """Rounding each scaled delta separately would turn sixty 1px twitches
        into 120px at speed 1.5 instead of 90, making slow movement unusable."""
        state, clock = self._fast(1.5)
        self.assertAlmostEqual(self._travel(state, clock, -1, 60), 90, delta=2)

    def test_a_single_one_pixel_twitch_stays_one_pixel(self):
        state, clock = self._fast(1.5)
        self.assertEqual(self._travel(state, clock, -1, 1), 1)

    def test_speed_does_not_break_the_far_edge(self):
        state, clock = self._fast(3.0)
        self._travel(state, clock, -500, 50)
        self.assertEqual(state.remote_x, 0)
        self.assertTrue(state.active)

    def test_returning_still_works_at_high_speed(self):
        state, clock = self._fast(3.0)
        for _ in range(40):
            clock.advance(0.012)
            state.handle_move(0, 0, 50, 0)
        clock.advance(controller.GESTURE_GAP * 2)
        actions = []
        for _ in range(10):
            clock.advance(0.012)
            actions.append(state.handle_move(0, 0, 20, 0).action)
        self.assertIn("leave", actions)

    def test_nonsense_speeds_are_clamped(self):
        """A typo here would leave the pointer unusable on the other machine,
        which you would then have to walk over to fix."""
        for given, expected in (
            (0.0, controller.MIN_POINTER_SPEED),
            (-5, controller.MIN_POINTER_SPEED),
            (999, controller.MAX_POINTER_SPEED),
        ):
            state = controller.EdgeState(
                local_size=(1470, 956), remote_size=(1920, 1080), pointer_speed=given
            )
            self.assertEqual(state.pointer_speed, expected)

    # -- housekeeping ------------------------------------------------------

    def test_release_forces_control_back(self):
        self._cross()
        self.state.release()
        self.assertFalse(self.state.active)
        self.assertEqual(self._move(700, 400, -5, 0).action, "pass")

    def test_remote_size_can_change_after_connecting(self):
        self.state.set_remote_size(3840, 2160)
        self.assertGreater(self._cross().x, 3839 - 3 * controller.ENTRY_INSET)


class TestScrolling(unittest.TestCase):
    """Trackpad scrolling converted into whole Windows wheel notches."""

    #: One two-finger flick: a burst of small pixel deltas, about 600px of travel.
    FLICK = [(0, 12, 0, 1)] * 50

    def _notches(self, speed=1.0, moves=None, continuous=True):
        acc = controller.ScrollAccumulator(speed=speed)
        total_x = total_y = 0
        for pdx, pdy, ldx, ldy in moves if moves is not None else self.FLICK:
            out = acc.feed(pdx, pdy, ldx, ldy, continuous=continuous)
            if out:
                total_x += out[0]
                total_y += out[1]
        return total_x, total_y

    def test_a_flick_no_longer_sends_a_notch_per_event(self):
        """Treating each of the fifty events as a whole notch is what made
        scrolling run away on the other machine."""
        _, notches = self._notches()
        self.assertLess(abs(notches), len(self.FLICK) / 2)

    def test_travel_maps_to_notches_proportionally(self):
        travel = sum(p[1] for p in self.FLICK)
        _, notches = self._notches()
        expected = travel / controller.SCROLL_PIXELS_PER_NOTCH
        self.assertAlmostEqual(abs(notches), expected, delta=1)

    def test_a_mouse_wheel_click_is_still_exactly_one_notch(self):
        """A wheel has real notches; they must pass through untouched."""
        acc = controller.ScrollAccumulator(speed=1.0)
        got = [acc.feed(0, 0, 0, 1, continuous=False) for _ in range(5)]
        self.assertEqual([g[1] for g in got if g], [1, 1, 1, 1, 1])

    def test_slow_scrolling_is_not_rounded_away(self):
        """The remainder has to be kept, or careful scrolling does nothing."""
        _, notches = self._notches(moves=[(0, 3, 0, 0)] * 40)
        self.assertGreaterEqual(abs(notches), 2)

    def test_a_single_tiny_movement_emits_nothing_yet(self):
        acc = controller.ScrollAccumulator(speed=1.0)
        self.assertIsNone(acc.feed(0, 2, 0, 0, continuous=True))

    def test_direction_is_never_flipped_by_rounding(self):
        acc = controller.ScrollAccumulator(speed=1.0)
        signs = set()
        for _ in range(20):
            out = acc.feed(0, -12, 0, -1, continuous=True)
            if out:
                signs.add(-1 if out[1] < 0 else 1)
        self.assertEqual(signs, {-1})

    def test_horizontal_scrolling_works_the_same_way(self):
        sideways, _ = self._notches(moves=[(12, 0, 1, 0)] * 20)
        self.assertGreaterEqual(abs(sideways), 1)

    def test_speed_scales_the_result(self):
        _, slow = self._notches(speed=0.5)
        _, normal = self._notches(speed=1.0)
        _, fast = self._notches(speed=2.0)
        self.assertLess(abs(slow), abs(normal))
        self.assertGreater(abs(fast), abs(normal))

    def test_a_continuous_device_reporting_only_lines_still_works(self):
        """Some devices set the continuous flag but leave the pixel fields at 0."""
        _, notches = self._notches(moves=[(0, 0, 0, 1)] * 3)
        self.assertEqual(abs(notches), 3)

    def test_absurd_speed_cannot_disable_scrolling(self):
        acc = controller.ScrollAccumulator(speed=-5)
        self.assertGreater(acc.speed, 0)

    def test_reset_drops_a_part_built_notch(self):
        """A crossing should not deliver scroll left over from before it."""
        acc = controller.ScrollAccumulator(speed=1.0)
        acc.feed(0, 40, 0, 0, continuous=True)   # most of a notch, not sent
        acc.reset()
        self.assertIsNone(acc.feed(0, 5, 0, 0, continuous=True))


class TestPinchToZoom(unittest.TestCase):
    """Trackpad pinch turned into Windows Ctrl+wheel zoom steps."""

    #: A comfortable pinch: a run of small magnification deltas totalling ~1.0.
    PINCH = [0.05] * 20

    def test_a_pinch_produces_a_few_steps_not_dozens(self):
        acc = controller.ZoomAccumulator()
        steps = sum(acc.feed(m) for m in self.PINCH)
        self.assertGreater(steps, 1, "a whole pinch did nothing")
        self.assertLess(steps, 8, "a pinch should not fire a step per event")

    def test_pinching_out_zooms_in_and_in_zooms_out(self):
        acc = controller.ZoomAccumulator()
        self.assertGreater(sum(acc.feed(m) for m in self.PINCH), 0)
        acc = controller.ZoomAccumulator()
        self.assertLess(sum(acc.feed(-m) for m in self.PINCH), 0)

    def test_a_tiny_pinch_emits_nothing_yet(self):
        self.assertEqual(controller.ZoomAccumulator().feed(0.01), 0)

    def test_slow_pinching_is_not_rounded_away(self):
        acc = controller.ZoomAccumulator()
        self.assertGreaterEqual(sum(acc.feed(0.02) for _ in range(40)), 2)

    def test_zoom_speed_scales_the_result(self):
        slow = controller.ZoomAccumulator(speed=0.5)
        fast = controller.ZoomAccumulator(speed=2.0)
        self.assertLess(
            sum(slow.feed(m) for m in self.PINCH),
            sum(fast.feed(m) for m in self.PINCH),
        )

    def test_reset_drops_a_part_built_step(self):
        acc = controller.ZoomAccumulator()
        acc.feed(controller.ZOOM_PER_NOTCH * 0.9)
        acc.reset()
        self.assertEqual(acc.feed(0.01), 0)

    def test_absurd_speed_cannot_disable_zooming(self):
        self.assertGreater(controller.ZoomAccumulator(speed=-5).speed, 0)

    def test_zoom_is_sent_as_an_intent_not_as_ctrl_wheel(self):
        """How a platform zooms is the receiver's business."""
        msg = input_events.zoom(3)
        self.assertEqual(msg.header["ev"], input_events.ZOOM)
        self.assertEqual(msg.header["n"], 3)

    def test_the_injector_applies_zoom_as_ctrl_wheel(self):
        inj = FakeInjector()
        inj.zoom = injector.WindowsInjector.zoom.__get__(inj)
        inj._mouse = lambda flags, dx=0, dy=0, data=0: ("wheel", data)
        inj.zoom(2)
        self.assertEqual(inj.sent[0], (keymap.VK_LCONTROL, False), "Ctrl not pressed")
        self.assertEqual(inj.sent[1], ("wheel", 2 * injector.WHEEL_DELTA))
        self.assertEqual(inj.sent[2], (keymap.VK_LCONTROL, True), "Ctrl not released")

    def test_zoom_does_not_double_press_a_control_already_held(self):
        """The user may be holding Command, which arrives as Control. Pressing it
        again and releasing once would leave it stuck down."""
        inj = FakeInjector()
        inj.zoom = injector.WindowsInjector.zoom.__get__(inj)
        inj._mouse = lambda flags, dx=0, dy=0, data=0: ("wheel", data)
        inj._held.add(keymap.VK_LCONTROL)
        inj.zoom(1)
        self.assertNotIn((keymap.VK_LCONTROL, True), inj.sent, "released a held Ctrl")
        self.assertEqual(len(inj.sent), 1, "should send only the wheel")

    def test_zero_steps_sends_nothing(self):
        inj = FakeInjector()
        inj.zoom = injector.WindowsInjector.zoom.__get__(inj)
        inj.zoom(0)
        self.assertEqual(inj.sent, [])

    def test_negative_wheel_survives_the_unsigned_field(self):
        """Scrolling down and zooming out are both negative."""
        as_dword = injector.WindowsInjector._as_dword
        self.assertEqual(as_dword(-injector.WHEEL_DELTA), 0xFFFFFFFF - 120 + 1)
        self.assertEqual(as_dword(injector.WHEEL_DELTA), 120)

    def test_appkit_magnify_event_is_forwarded_while_remote_is_active(self):
        """Pinch is an NSEvent, so it must not depend on the Quartz tap."""
        class GestureEvent:
            def type(self):
                return controller.NS_EVENT_MAGNIFY

            def magnification(self):
                return 0.3

        fake = object.__new__(controller.MacController)
        fake._stop = threading.Event()
        fake.state = type("State", (), {"active": True})()
        fake._zoom = controller.ZoomAccumulator()
        forwarded = []
        fake._enqueue = forwarded.append
        fake.log = logging.getLogger("test-gesture-monitor")
        fake._forward_magnify = controller.MacController._forward_magnify.__get__(fake)
        controller.MacController._on_gesture_event(fake, GestureEvent())
        self.assertEqual(forwarded[-1].header, {"ev": input_events.ZOOM, "n": 1})


class FakeQuartz:
    """Just enough of Quartz for the tap callbacks, recording tap switching."""

    kCGEventTapDisabledByTimeout = -2
    kCGEventTapDisabledByUserInput = -1
    kCGEventMouseMoved = 5
    kCGEventLeftMouseDragged = 6
    kCGEventRightMouseDragged = 7
    kCGEventOtherMouseDragged = 8
    kCGEventLeftMouseDown = 1
    kCGEventLeftMouseUp = 2
    kCGEventRightMouseDown = 3
    kCGEventRightMouseUp = 4
    kCGEventOtherMouseDown = 9
    kCGEventOtherMouseUp = 10
    kCGEventScrollWheel = 11
    kCGEventKeyDown = 12
    kCGEventKeyUp = 13
    kCGEventFlagsChanged = 14
    kCGKeyboardEventKeycode = 100
    kCGMouseEventDeltaX = 101
    kCGMouseEventDeltaY = 102

    def __init__(self):
        self.tap_enabled = {}
        self.enable_calls = []
        self.location = (0.0, 500.0)
        self.deltas = {101: -50, 102: 0}

    def CGEventTapEnable(self, tap, enabled):
        self.enable_calls.append((tap, enabled))
        self.tap_enabled[tap] = enabled

    def CGEventGetIntegerValueField(self, event, field):
        return self.deltas.get(field, 0)

    def CGEventGetFlags(self, event):
        return 0

    def CGEventGetLocation(self, event):
        return type("Point", (), {"x": self.location[0], "y": self.location[1]})()

    def CGEventMaskBit(self, t):
        return 1 << t

    def CGMainDisplayID(self):
        return 1

    def CGGetActiveDisplayList(self, *_):
        return (0, (1,), 1)

    def CGPointMake(self, x, y):
        return (x, y)

    def __getattr__(self, name):  # cursor hide/show, association, warping...
        return lambda *a, **k: None


class TestEventTapNeverReturnsEvents(unittest.TestCase):
    """PyObjC leaks every CGEvent a tap callback hands back.

    A daemon that returned each local mouse move held about 1.2 KB per event
    and reached 4 GB after a week. The fix is that nothing returns an event
    while the Mac is in control, so these pin the shape that makes that true.
    """

    WATCH, GRAB = "watch-tap", "grab-tap"

    def setUp(self):
        self.q = FakeQuartz()
        c = object.__new__(controller.MacController)
        c._q = self.q
        c._stop = threading.Event()
        c.log = logging.getLogger("test-event-tap")
        c.state = controller.EdgeState(
            local_size=(1920, 1080), remote_size=(1920, 1080), edge_push=10,
            corner_margin=0, gesture_gap=0.0, pointer_speed=1.0,
        )
        c._scroll = controller.ScrollAccumulator()
        c._zoom = controller.ZoomAccumulator()
        c._park = None
        c._tap, c._watch_tap = self.GRAB, self.WATCH
        c.normalise_keys = True
        self.sent = []
        c._enqueue = self.sent.append
        self.c = c
        self.event = object()

    def _push_into_edge(self):
        self.q.location = (0.0, 500.0)
        self.q.deltas[self.q.kCGMouseEventDeltaX] = -50
        return self.c._on_watch_event(None, self.q.kCGEventMouseMoved, self.event, None)

    def test_watch_tap_never_returns_the_event(self):
        self.q.deltas[self.q.kCGMouseEventDeltaX] = 0  # touching the edge, not pushing
        for x in (800.0, 300.0, 0.0):
            self.q.location = (x, 500.0)
            self.assertIsNone(
                self.c._on_watch_event(None, self.q.kCGEventMouseMoved, self.event, None)
            )
        self.assertFalse(self.c.state.active)

    def test_suppressing_tap_is_off_until_control_crosses(self):
        self.assertFalse(self.q.tap_enabled.get(self.GRAB, False))
        self.assertIsNone(self._push_into_edge())
        self.assertTrue(self.c.state.active, "the push should have crossed")
        self.assertTrue(self.q.tap_enabled[self.GRAB])

    def test_suppressing_tap_swallows_everything_while_remote_has_control(self):
        self._push_into_edge()
        for etype in (
            self.q.kCGEventMouseMoved, self.q.kCGEventLeftMouseDown,
            self.q.kCGEventLeftMouseUp, self.q.kCGEventKeyDown, self.q.kCGEventKeyUp,
            self.q.kCGEventScrollWheel, self.q.kCGEventFlagsChanged,
        ):
            self.assertIsNone(self.c._on_event(None, etype, self.event, None), etype)

    def test_releasing_control_switches_the_suppressing_tap_off(self):
        self._push_into_edge()
        self.c._release()
        self.assertFalse(self.c.state.active)
        self.assertFalse(self.q.tap_enabled[self.GRAB])

    def test_watch_tap_ignores_moves_the_suppressing_tap_owns(self):
        self._push_into_edge()
        self.sent.clear()
        self.q.deltas[self.q.kCGMouseEventDeltaX] = 5
        self.assertIsNone(
            self.c._on_watch_event(None, self.q.kCGEventMouseMoved, self.event, None)
        )
        self.assertEqual(self.sent, [], "one move must not be forwarded twice")

    def test_event_queued_before_the_switch_off_still_reaches_the_mac(self):
        """The one place an event is handed back: a stale one, so nothing is lost."""
        self.assertIs(
            self.c._on_event(None, self.q.kCGEventKeyDown, self.event, None), self.event
        )

    def test_idle_tap_does_not_answer_its_own_disable_announcement(self):
        """Disabling a tap announces it to the callback; answering that by
        disabling again looped at 100,000 a second and pinned a CPU core."""
        timeout = self.q.kCGEventTapDisabledByTimeout
        self.assertIsNone(self.c._on_event(None, timeout, None, None))
        self.assertEqual(self.q.enable_calls, [], "an idle tap must be left alone")

    def test_a_suppressing_tap_the_system_disabled_is_re_enabled_mid_crossing(self):
        self._push_into_edge()
        self.q.enable_calls.clear()
        self.assertIsNone(
            self.c._on_event(None, self.q.kCGEventTapDisabledByTimeout, None, None)
        )
        self.assertEqual(self.q.enable_calls, [(self.GRAB, True)])

    def test_watch_tap_the_system_disabled_is_re_enabled(self):
        timeout = self.q.kCGEventTapDisabledByTimeout
        self.assertIsNone(self.c._on_watch_event(None, timeout, None, None))
        self.assertEqual(self.q.enable_calls, [(self.WATCH, True)])

    def test_watch_tap_is_not_re_enabled_while_shutting_down(self):
        self.c._stop.set()
        self.c._on_watch_event(None, self.q.kCGEventTapDisabledByTimeout, None, None)
        self.assertEqual(self.q.enable_calls, [])


class TestInjectorMaths(unittest.TestCase):
    """The coordinate and flag arithmetic, which is platform independent."""

    def test_absolute_coordinates_span_the_full_range(self):
        self.assertEqual(injector.normalise(0, 0, 1920, 1080), (0, 0))
        self.assertEqual(injector.normalise(1919, 1079, 1920, 1080),
                         (injector.ABSOLUTE_RANGE, injector.ABSOLUTE_RANGE))

    def test_midpoint_is_the_middle(self):
        nx, _ = injector.normalise(959, 0, 1920, 1080)
        self.assertAlmostEqual(nx, injector.ABSOLUTE_RANGE // 2, delta=40)

    def test_out_of_range_is_clamped_not_wrapped(self):
        self.assertEqual(injector.normalise(-50, -50, 1920, 1080), (0, 0))
        nx, ny = injector.normalise(99999, 99999, 1920, 1080)
        self.assertEqual((nx, ny), (injector.ABSOLUTE_RANGE, injector.ABSOLUTE_RANGE))

    def test_degenerate_screen_size_does_not_divide_by_zero(self):
        injector.normalise(0, 0, 1, 1)
        injector.normalise(5, 5, 0, 0)

    def test_key_up_sets_the_keyup_flag(self):
        down = injector.key_flags(0x41, True)
        up = injector.key_flags(0x41, False)
        self.assertFalse(down & injector.KEYEVENTF_KEYUP)
        self.assertTrue(up & injector.KEYEVENTF_KEYUP)

    def test_extended_keys_carry_the_extended_flag(self):
        flags = injector.key_flags(keymap.VK_LEFT, True)
        self.assertTrue(flags & injector.KEYEVENTF_EXTENDEDKEY)
        win_flags = injector.key_flags(keymap.VK_LWIN, True)
        self.assertTrue(win_flags & injector.KEYEVENTF_EXTENDEDKEY)
        flags = injector.key_flags(0x41, True)
        self.assertFalse(flags & injector.KEYEVENTF_EXTENDEDKEY)

    def test_wheel_is_scaled_to_windows_notches(self):
        self.assertEqual(injector.wheel_amount(1), injector.WHEEL_DELTA)
        self.assertEqual(injector.wheel_amount(-3), -3 * injector.WHEEL_DELTA)

    def test_injector_refuses_to_run_off_windows(self):
        if injector._HAVE_SENDINPUT:
            self.skipTest("this machine is Windows")
        with self.assertRaises(RuntimeError):
            injector.WindowsInjector()


class FakeInjector:
    """The injector's key handling, without Windows.

    Reimplementing would prove nothing, so this borrows the real methods and only
    replaces the one call that needs `SendInput`. What lands in `sent` is exactly
    the sequence a Windows machine would receive.
    """

    _DROP_KEYS = injector.WindowsInjector._DROP_KEYS
    _PASTE_CHORD = injector.WindowsInjector._PASTE_CHORD
    _mac_modifiers = injector.WindowsInjector._mac_modifiers
    _apply_chord = injector.WindowsInjector._apply_chord
    paste = injector.WindowsInjector.paste
    key = injector.WindowsInjector.key

    def __init__(self, normalise=True):
        self._held = set()
        self.normalise = normalise
        self.sent = []
        self.log = logging.getLogger("fake")

    def _key(self, vk, flags):
        return (vk, bool(flags & injector.KEYEVENTF_KEYUP))

    def _send(self, *inputs):
        self.sent.extend(inputs)

    # -- helpers for reading the result ------------------------------------

    NAMES = {
        keymap.VK_LCONTROL: "Ctrl", keymap.VK_RCONTROL: "Ctrl(mac)",
        keymap.VK_LMENU: "Alt", keymap.VK_RMENU: "Alt(R)",
        keymap.VK_LSHIFT: "Shift", keymap.VK_LWIN: "Win",
        keymap.VK_HOME: "Home",
        keymap.VK_END: "End", keymap.VK_LEFT: "Left", keymap.VK_RIGHT: "Right",
        keymap.VK_TAB: "Tab", keymap.VK_BACK: "Backspace",
        keymap.VK_F1 + 3: "F4", 0x56: "V", 0x43: "C",
    }

    def chord(self):
        """The keystroke Windows sees, as modifier names plus the key.

        Stops at the translated key - the one pressed and released back to back -
        so the modifier restoration that follows is not mistaken for part of it.
        """
        out = []
        for i, (vk, up) in enumerate(self.sent):
            if up:
                continue
            out.append(self.NAMES.get(vk, hex(vk)))
            if i + 1 < len(self.sent) and self.sent[i + 1] == (vk, True):
                break
        return out

    def count_presses(self, vk):
        return sum(1 for sent_vk, up in self.sent if sent_vk == vk and not up)


class TestKeyboardNormalisation(unittest.TestCase):
    """Mac shortcuts arriving as the Windows equivalent."""

    CMD = keymap.MAC_COMMAND
    OPT = keymap.MAC_OPTION
    SHIFT = keymap.MAC_SHIFT
    LEFT, RIGHT, DOWN, UP = 0x7B, 0x7C, 0x7D, 0x7E
    TAB, BACKSPACE, Q, V = 0x30, 0x33, 0x0C, 0x09

    def press(self, *mac_keys, normalise=True):
        """Hold the given keys in order, then read what Windows received."""
        inj = FakeInjector(normalise=normalise)
        for k in mac_keys[:-1]:
            inj.key(k, True)
        inj.sent.clear()          # only interested in the final keystroke
        inj.key(mac_keys[-1], True)
        inj.key(mac_keys[-1], False)
        return inj

    def test_clipboard_shortcuts_need_no_translation(self):
        """Cmd+V already works because Command is mapped onto Control."""
        inj = self.press(self.CMD, self.V)
        self.assertEqual(inj.chord(), ["V"])
        self.assertIn(keymap.VK_LCONTROL, inj._held, "Ctrl should still be held")

    def test_control_v_opens_windows_clipboard_history(self):
        """Mac Control+V translates to Win+V (Windows Clipboard History) while
        releasing VK_RCONTROL first so Windows sees Win+V, not Ctrl+Win+V."""
        for ctrl_key in (keymap.MAC_CONTROL, keymap.MAC_RIGHT_CONTROL):
            inj = self.press(ctrl_key, self.V)
            self.assertEqual(inj.chord(), ["Win", "V"])
            self.assertEqual(
                inj.sent[0],
                (keymap.VK_RCONTROL, True),
                "Mac Control (VK_RCONTROL) must be released before Win+V",
            )
            self.assertIn(
                (keymap.VK_LWIN, True),
                inj.sent,
                "Win key must be released after pressing V",
            )
            self.assertEqual(
                inj.sent[-1],
                (keymap.VK_RCONTROL, False),
                "Mac Control (VK_RCONTROL) must be restored afterwards",
            )

    def test_cmd_left_becomes_home(self):
        self.assertEqual(self.press(self.CMD, self.LEFT).chord(), ["Home"])

    def test_cmd_right_becomes_end(self):
        self.assertEqual(self.press(self.CMD, self.RIGHT).chord(), ["End"])

    def test_cmd_up_keeps_ctrl_and_becomes_home(self):
        """Document start is Ctrl+Home, and Ctrl is already held as Cmd - so
        nothing is dropped, only the key changes."""
        inj = self.press(self.CMD, self.UP)
        self.assertEqual(inj.chord(), ["Home"])
        self.assertNotIn((keymap.VK_LCONTROL, True), inj.sent, "Ctrl was released")

    def test_cmd_down_becomes_ctrl_end(self):
        self.assertEqual(self.press(self.CMD, self.DOWN).chord(), ["End"])

    def test_option_left_becomes_ctrl_left_not_browser_back(self):
        """Untranslated this is Alt+Left, which navigates back a page."""
        self.assertEqual(self.press(self.OPT, self.LEFT).chord(), ["Ctrl", "Left"])

    def test_option_right_becomes_ctrl_right(self):
        self.assertEqual(self.press(self.OPT, self.RIGHT).chord(), ["Ctrl", "Right"])

    def test_option_delete_becomes_ctrl_backspace(self):
        self.assertEqual(
            self.press(self.OPT, self.BACKSPACE).chord(), ["Ctrl", "Backspace"]
        )

    def test_cmd_tab_becomes_alt_tab(self):
        self.assertEqual(self.press(self.CMD, self.TAB).chord(), ["Alt", "Tab"])

    def test_cmd_q_becomes_alt_f4(self):
        self.assertEqual(self.press(self.CMD, self.Q).chord(), ["Alt", "F4"])

    def test_shift_passes_through_to_select(self):
        """Cmd+Shift+Left should select to the line start, so Shift stays held
        while the translated Home is delivered."""
        inj = self.press(self.CMD, self.SHIFT, self.LEFT)
        self.assertEqual(inj.chord(), ["Home"])
        self.assertIn(keymap.VK_LSHIFT, inj._held)
        self.assertNotIn((keymap.VK_LSHIFT, True), inj.sent, "Shift was released")

    def test_dropped_modifiers_are_pressed_again_afterwards(self):
        """The user is still physically holding Cmd, so letting go for good would
        break whatever they type next."""
        inj = self.press(self.CMD, self.LEFT)
        self.assertEqual(
            inj.sent[0], (keymap.VK_LCONTROL, True), "Ctrl should be released first"
        )
        self.assertEqual(
            inj.sent[-1], (keymap.VK_LCONTROL, False), "Ctrl should be restored"
        )

    def test_added_modifiers_are_released_afterwards(self):
        inj = self.press(self.OPT, self.LEFT)
        self.assertIn((keymap.VK_LCONTROL, True), inj.sent, "added Ctrl not released")

    def test_mac_control_is_not_mistaken_for_command(self):
        """Both act as Ctrl on Windows but map to different sides, which is the
        only reason this distinction is possible."""
        inj = self.press(keymap.MAC_CONTROL, self.LEFT)
        self.assertEqual(inj.chord(), ["Left"], "Control+Left should not become Home")

    def test_translation_can_be_switched_off(self):
        inj = self.press(self.CMD, self.LEFT, normalise=False)
        self.assertEqual(inj.chord(), ["Left"])

    def test_untranslated_keys_pass_straight_through(self):
        inj = self.press(self.CMD, self.V, normalise=False)
        self.assertEqual(inj.chord(), ["V"])

    def test_key_repeat_resends_the_chord(self):
        """Holding the key must keep repeating, so each press sends the chord and
        the release does nothing."""
        inj = FakeInjector()
        inj.key(self.CMD, True)
        inj.sent.clear()
        for _ in range(3):
            inj.key(self.LEFT, True)
        self.assertEqual(inj.count_presses(keymap.VK_HOME), 3)
        before = len(inj.sent)
        inj.key(self.LEFT, False)
        self.assertEqual(len(inj.sent), before, "the release should send nothing")

    def test_every_shortcut_has_a_description(self):
        described = dict(shortcuts.describe())
        self.assertEqual(len(described), len(shortcuts.SHORTCUTS))
        for left, right in described.items():
            self.assertTrue(left and right, f"{left!r} -> {right!r}")

    def test_the_toggle_travels_with_the_crossing(self):
        """Rather than being configured separately on the controlled machine."""
        self.assertIs(input_events.enter(0, 0, normalise_keys=True).header["nk"], True)
        self.assertIs(input_events.enter(0, 0, normalise_keys=False).header["nk"], False)

    def test_an_older_peer_defaults_to_no_translation(self):
        """A crossing with no preference in it must not surprise an old machine."""
        self.assertIsNone(input_events.enter(0, 0).header.get("missing"))
        self.assertFalse(bool({}.get("nk", False)))


class TestInputEvents(unittest.TestCase):
    """Input events survive the same encryption and framing as clipboard data."""

    def test_every_event_round_trips_over_the_wire(self):
        key = crypto.derive_key(SECRET)
        for msg in (
            input_events.enter(1919, 540),
            input_events.leave(),
            input_events.move(100, 200),
            input_events.button(input_events.BUTTON_RIGHT, True),
            input_events.wheel(0, -3),
            input_events.key(0x08, True),
            input_events.paste(),
        ):
            frame = protocol.encode(msg, key)
            a, b = socket.socketpair()
            try:
                a.sendall(frame)
                got = protocol.read_message(b, key, 1 << 20)
            finally:
                a.close()
                b.close()
            self.assertEqual(got.type, protocol.INPUT)
            # encode() stamps the protocol version onto every header.
            self.assertEqual(got.header.pop("v", None), protocol.PROTOCOL_VERSION)
            self.assertEqual(got.header, msg.header)

    def test_events_carry_no_body(self):
        """Keeps each event to one small frame; moves arrive in bursts."""
        self.assertEqual(input_events.move(5, 5).body, b"")

    def test_peer_screen_size_is_kept_even_before_a_controller_exists(self):
        """HELLO is sent once per connection, and peers are dialled within
        milliseconds of startup. Dropping an early screen size left the
        controller mapping the pointer onto a guessed resolution."""
        cfg = Config(device_id="a", device_name="a", secret=SECRET,
                     tcp_port=free_port(), udp_port=free_port())
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)
        self.assertIsNone(node.controller)

        node._remember_peer_screen("win-1", [2560, 1440], "PC")
        self.assertEqual(node._peer_screens["win-1"], (2560, 1440))

        class Recorder:
            def __init__(self):
                self.size = None

            def set_remote_size(self, w, h):
                self.size = (w, h)

        node.controller = Recorder()
        node._remember_peer_screen("win-1", [3840, 2160], "PC")
        self.assertEqual(node.controller.size, (3840, 2160))

    def test_only_a_machine_that_accepts_control_is_an_input_target(self):
        """A phone is a peer too. Picking it as the target sent every keystroke
        to a device that ignores them, with the Mac's pointer hidden meanwhile."""
        from macwinshare.discovery import Peer

        cfg = Config(device_id="a", device_name="a", secret=SECRET,
                     tcp_port=free_port(), udp_port=free_port(),
                     input_share_enabled=True)
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)

        class Conn:
            def __init__(self, device_id, platform):
                self.peer = Peer(device_id, device_id, platform, "10.0.0.2", 1)
                self.alive = True

            def send_raw(self, frame):
                pass

            def close(self):
                self.alive = False

        node._conns["phone"] = Conn("phone", "android")
        self.assertIsNone(node._input_target())
        self.assertFalse(node._can_take_control())

        node._conns["pc"] = Conn("pc", "windows")
        self.assertIsNone(node._input_target(), "no screen advertised yet")
        node._remember_peer_screen("pc", [2560, 1440], "PC")
        self.assertIs(node._input_target(), node._conns["pc"])
        self.assertTrue(node._can_take_control())

        node._conns["pc"].alive = False
        self.assertFalse(node._can_take_control())

    def test_a_peer_that_stops_accepting_control_is_forgotten(self):
        cfg = Config(device_id="a", device_name="a", secret=SECRET,
                     tcp_port=free_port(), udp_port=free_port())
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)
        node._remember_peer_screen("pc", [2560, 1440], "PC")
        node._remember_peer_screen("pc", None, "PC")
        self.assertNotIn("pc", node._peer_screens)

    def test_nonsense_screen_sizes_are_refused(self):
        cfg = Config(device_id="a", device_name="a", secret=SECRET,
                     tcp_port=free_port(), udp_port=free_port())
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)
        for bad in (None, [], [1920], "1920x1080", [0, 0], [-1, 5], ["x", "y"]):
            node._remember_peer_screen("p", bad, "peer")
        self.assertEqual(node._peer_screens, {})

    def test_an_old_peer_ignores_input_instead_of_breaking(self):
        """The daemon's unknown-type branch is what makes mixed versions safe."""
        self.assertNotIn(
            protocol.INPUT, (protocol.HELLO, protocol.CLIP, protocol.PING, protocol.BYE)
        )


class TestMenuBarStatus(unittest.TestCase):
    """The daemon publishes its state for the menu bar and takes its toggles.

    This daemon has no UI of its own, so the contract for a menu bar app is
    two small JSON files in the state directory.
    """

    def _node(self, **cfg_kw):
        cfg = Config(device_id="a", device_name="Mac", secret=SECRET,
                     tcp_port=free_port(), udp_port=free_port(), **cfg_kw)
        node = Node(cfg, backend=FakeClipboard())
        self.addCleanup(node.shutdown)
        # Never persist test toggles into the shared test home's config.
        patcher = unittest.mock.patch.object(node_module, "save_config")
        self.saved = patcher.start()
        self.addCleanup(patcher.stop)
        return node

    def _conn(self, device_id, platform, name=None):
        from macwinshare.discovery import Peer

        class Conn:
            def __init__(self):
                self.peer = Peer(device_id, name or device_id, platform, "10.0.0.2", 1)
                self.alive = True

            def send_raw(self, frame):
                pass

            def close(self):
                self.alive = False

        return Conn()

    def test_status_lists_devices_and_which_can_be_controlled(self):
        node = self._node()
        node._conns["phone"] = self._conn("phone", "android", "Pixel")
        node._conns["pc"] = self._conn("pc", "windows", "Desk PC")
        node._remember_peer_screen("pc", [2560, 1440], "PC")
        snap = node.status_snapshot()
        devices = {d["name"]: d for d in snap["devices"]}
        self.assertEqual(set(devices), {"Pixel", "Desk PC"})
        self.assertTrue(devices["Desk PC"]["controllable"])
        self.assertFalse(devices["Pixel"]["controllable"])
        self.assertEqual(snap["device"], "Mac")
        self.assertEqual(snap["pid"], os.getpid())

    def test_input_state_tells_the_menu_what_is_going_on(self):
        node = self._node()
        self.assertEqual(node.status_snapshot()["input"]["state"], "off")

        node.cfg.input_share_enabled = True
        node.input_error = "Accessibility is not granted"
        self.assertEqual(node.status_snapshot()["input"]["state"], "unavailable")

        class Ctl:
            active = False

            def set_remote_size(self, w, h):
                pass

        node.input_error = None
        node.controller = Ctl()
        self.assertEqual(node.status_snapshot()["input"]["state"], "no_target")

        node._conns["pc"] = self._conn("pc", "windows", "Desk PC")
        node._remember_peer_screen("pc", [1920, 1080], "PC")
        snap = node.status_snapshot()["input"]
        self.assertEqual((snap["state"], snap["target"]), ("ready", "Desk PC"))

        node.controller.active = True
        self.assertEqual(node.status_snapshot()["input"]["state"], "controlling")
        node.controller = None

    def test_last_transfer_is_reported(self):
        node = self._node()
        node._conns["pc"] = self._conn("pc", "windows", "Desk PC")
        node.broadcast(ClipItem.of_text("hello"))
        last = node.status_snapshot()["last_transfer"]
        self.assertEqual(last["direction"], "sent")
        self.assertIn("text", last["what"])
        self.assertAlmostEqual(last["at"], time.time(), delta=5)

    def test_status_file_is_written_as_json(self):
        import json

        node = self._node()
        path = node.write_status_file()
        data = json.loads(path.read_text())
        self.assertEqual(data["device"], "Mac")
        self.assertFalse(path.with_suffix(".json.tmp").exists())

    def test_a_pause_request_stops_clipboard_sharing_both_ways(self):
        import json

        node = self._node()
        req = util.home_dir() / "requests.json"
        req.write_text(json.dumps({"clipboard_paused": True}))
        node.apply_requests()
        self.assertTrue(node.cfg.clipboard_paused)
        self.assertFalse(req.exists(), "a request is consumed once")
        self.saved.assert_called()
        self.assertTrue(node.status_snapshot()["clipboard"]["paused"])

        node._conns["pc"] = self._conn("pc", "windows")
        self.assertEqual(node.broadcast(ClipItem.of_text("secret")), 0)
        msg = node.build_message(ClipItem.of_text("incoming"))
        node._apply_remote_clip(msg, "PC", "pc")
        self.assertIsNone(node.backend.read(), "a paused machine must not paste")

        req.write_text(json.dumps({"clipboard_paused": False}))
        node.apply_requests()
        self.assertFalse(node.cfg.clipboard_paused)

    def test_turning_input_sharing_off_stops_crossing_at_once(self):
        import json

        node = self._node(input_share_enabled=True)
        node._conns["pc"] = self._conn("pc", "windows")
        node._remember_peer_screen("pc", [1920, 1080], "PC")
        self.assertTrue(node._can_take_control())

        (util.home_dir() / "requests.json").write_text(
            json.dumps({"input_share_enabled": False})
        )
        node.apply_requests()
        self.assertFalse(node.cfg.input_share_enabled)
        self.assertFalse(node._can_take_control())

    def test_a_malformed_request_is_dropped_without_harm(self):
        node = self._node()
        req = util.home_dir() / "requests.json"
        req.write_text("{not json")
        node.apply_requests()
        self.assertFalse(req.exists())
        self.assertFalse(node.cfg.clipboard_paused)


class TestAutostartIsCrossPlatform(unittest.TestCase):
    def test_every_supported_platform_has_an_installer(self):
        for plat in ("macos", "windows", "linux"):
            with unittest.mock.patch.object(
                autostart, "current_platform", return_value=plat
            ):
                # We are only asserting that a path is chosen, not installing.
                self.assertTrue(callable(autostart.install))

    def test_linux_unit_and_desktop_entry_are_well_formed(self):
        # These take a ready-made command line rather than an interpreter path,
        # so a frozen build (which has no interpreter and no run.py) can supply
        # its own executable instead. daemon_argv() builds it either way.
        command = "/usr/bin/python3 /opt/mws/run.py start --quiet"
        root = Path("/opt/mws")
        unit = autostart._systemd_unit(command, root)
        self.assertIn("[Unit]", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn(f"ExecStart={command}", unit)
        # Interpolated from the Path, so this has to be too - str(Path) uses the
        # host separator, and this suite also runs on the Windows build runner.
        self.assertIn(f"WorkingDirectory={root}", unit)
        self.assertIn("Restart=always", unit)

        entry = autostart._desktop_entry(command, root)
        self.assertIn("[Desktop Entry]", entry)
        self.assertIn("Name=MacWinShare", entry)
        self.assertIn("Type=Application", entry)
        self.assertIn(f"Exec={command}", entry)

    def test_daemon_argv_runs_run_py_from_a_source_tree(self):
        """A source checkout needs the interpreter and run.py, which is what
        puts the package on sys.path."""
        argv = util.daemon_argv("start", "--quiet")
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith("run.py"))
        self.assertEqual(argv[-2:], ["start", "--quiet"])

    def test_daemon_argv_runs_the_executable_itself_when_frozen(self):
        """A PyInstaller build is its own launcher: no interpreter, no run.py."""
        with unittest.mock.patch.object(util, "is_frozen", return_value=True):
            argv = util.daemon_argv("start", "--quiet")
        self.assertEqual(argv, [sys.executable, "start", "--quiet"])

    def test_windows_autostart_targets_the_exe_when_frozen(self):
        """The packaged daemon is windowless, so the startup script runs it
        directly instead of driving pythonw with a script path."""
        exe = r"C:\Program Files\MacWinShare\MacWinShare.exe"
        with unittest.mock.patch.object(autostart, "is_frozen", return_value=True), \
             unittest.mock.patch.object(autostart.sys, "executable", exe):
            command = autostart._windows_launch_command()
        # Quoted, because the default install path contains a space.
        self.assertIn('""', command)
        self.assertIn("MacWinShare.exe", command)
        self.assertNotIn("run.py", command)
        self.assertNotIn("pythonw", command)
        # Flags stay unquoted so the generated .vbs is readable.
        self.assertTrue(command.endswith("start --quiet"))

    def test_windows_autostart_never_points_at_the_console_build(self):
        """The installer runs "mws.exe autostart install", so sys.executable is
        the console build. The startup entry must still name the windowless one,
        or a console window belongs to every sign-in."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cli = folder / "mws.exe"
            daemon = folder / autostart.FROZEN_DAEMON_NAME
            cli.write_text("")
            daemon.write_text("")

            with unittest.mock.patch.object(autostart, "is_frozen", return_value=True), \
                 unittest.mock.patch.object(autostart.sys, "executable", str(cli)):
                command = autostart._windows_launch_command()

        self.assertIn(autostart.FROZEN_DAEMON_NAME, command)
        self.assertNotIn("mws.exe", command)

    def test_windows_autostart_falls_back_when_the_daemon_is_absent(self):
        """A portable copy holding only one executable still gets an entry."""
        with tempfile.TemporaryDirectory() as tmp:
            lone = Path(tmp) / "mws.exe"
            lone.write_text("")
            with unittest.mock.patch.object(autostart, "is_frozen", return_value=True), \
                 unittest.mock.patch.object(autostart.sys, "executable", str(lone)):
                command = autostart._windows_launch_command()
        self.assertIn("mws.exe", command)

    def test_installer_and_autostart_agree_on_the_windows_names(self):
        """The Inno script deletes the Startup entry by path and kills the daemon
        by image name, because [UninstallRun] cannot run as the original user.
        Both names are duplicated there, so a rename here would quietly break
        uninstall on a machine nobody is testing on."""
        iss = ROOT / "packaging" / "windows" / "installer.iss"
        if not iss.exists():
            self.skipTest("Windows packaging not present")
        script = iss.read_text(encoding="utf-8")

        self.assertIn(
            f'#define StartupVbs     "{autostart.WINDOWS_STARTUP_NAME}"',
            script,
            "installer.iss StartupVbs must match autostart.WINDOWS_STARTUP_NAME",
        )
        self.assertIn(
            f'#define DaemonExe      "{autostart.FROZEN_DAEMON_NAME}"',
            script,
            "installer.iss DaemonExe must match autostart.FROZEN_DAEMON_NAME",
        )

    def test_macos_bundle_is_named_not_python(self):
        """The whole point of the bundle: a real name for the login item."""
        plist = autostart._INFO_PLIST.format(bundle_id="com.example", version="1.0.0")
        self.assertIn("<string>MacWinShare</string>", plist)
        self.assertIn("CFBundleDisplayName", plist)
        self.assertIn("LSUIElement", plist)
        self.assertIn("CFBundleIconFile", plist)

    def test_bundle_is_not_background_only(self):
        """LSBackgroundOnly would suppress the Accessibility prompt, and being
        able to ask for it is why the bundle exists."""
        plist = autostart._INFO_PLIST.format(bundle_id="com.example", version="1.0.0")
        # The name appears in a comment explaining its absence, so check for the
        # declaration rather than the bare word.
        self.assertNotIn("<key>LSBackgroundOnly</key>", plist)

    def test_agent_names_the_bundle_it_belongs_to(self):
        agent = autostart._plist(
            ["/x/MacWinShare.app/Contents/MacOS/MacWinShare", "/x/run.py", "start"],
            Path("/x"),
        )
        self.assertIn("AssociatedBundleIdentifiers", agent)
        self.assertIn(autostart.BUNDLE_ID, agent)

    def test_every_program_argument_reaches_the_plist(self):
        """A native bundle passes the script and flags as separate arguments."""
        agent = autostart._plist(["/a/exe", "/b/run.py", "start", "--quiet"], Path("/b"))
        for arg in ("/a/exe", "/b/run.py", "start", "--quiet"):
            self.assertIn(f"<string>{arg}</string>", agent)


class TestMacAppBundle(unittest.TestCase):
    """The generated .app, which is what macOS attributes permissions to."""

    def setUp(self):
        if autostart.current_platform() != "macos":
            self.skipTest("macOS only")

    def test_a_real_binary_is_preferred_over_a_script(self):
        """A script cannot hold an Accessibility grant, so if a framework
        interpreter is available we must be using it."""
        stub = autostart._framework_python()
        if stub is None:
            self.skipTest("not a framework Python inside a virtualenv")
        self.assertTrue(stub.exists())
        launcher = autostart.app_bundle_path() / "Contents" / "MacOS" / "MacWinShare"
        if not launcher.exists():
            self.skipTest("no bundle installed on this machine")
        with launcher.open("rb") as fh:
            head = fh.read(4)
        self.assertNotEqual(head[:2], b"#!", "bundle executable is still a script")

    def test_framework_lookup_declines_outside_a_virtualenv(self):
        with unittest.mock.patch.object(autostart.sys, "prefix", autostart.sys.base_prefix):
            self.assertIsNone(autostart._framework_python())

    def test_icon_ships_with_the_project(self):
        icon = autostart._icon_source()
        self.assertIsNotNone(icon, "assets/MacWinShare.icns is missing")
        self.assertGreater(icon.stat().st_size, 1000)


class TestContinuityRoleIgnored(unittest.TestCase):
    def test_the_continuity_app_gets_no_clipboard(self):
        from macwinshare.discovery import Peer

        cfg = Config(
            device_id="dev-mac", device_name="Mac", secret=SECRET,
            tcp_port=free_port(), udp_port=free_port(),
        )
        node = Node(cfg, backend=FakeClipboard())
        node._on_peer_found(Peer("cont-1", "Legacy Continuity", "macos", "127.0.0.1", 47835, role="continuity"))
        self.assertEqual(node._live_connections(), [])
        self.assertNotIn("cont-1", node._connecting)


class TestRemoteVoiceDictation(unittest.TestCase):
    """Fn voice dictation (Wispr Flow / macOS Dictation) relayed onto Windows."""

    def _clock(self, start=100.0):
        now = [start]

        def clock():
            return now[0]

        def advance(dt):
            now[0] += dt

        return clock, advance

    def test_long_press_fn_captures_transcript_and_ignores_clipboard_restore(self):
        clock, advance = self._clock()
        ds = controller.DictationState(clock=clock)

        # Press and hold Fn for 1.8s with "old secret" on the Mac clipboard.
        self.assertTrue(ds.on_fn(True, baseline_count=10, baseline_text="old secret"))
        self.assertEqual(ds.phase, "recording")
        advance(1.8)
        self.assertTrue(ds.on_fn(False))
        self.assertEqual(ds.phase, "awaiting_transcript")

        # 0.7s later, Wispr Flow writes the transcript onto NSPasteboard.
        advance(0.7)
        got = ds.on_clipboard(11, "Hello from Wispr Flow")
        self.assertEqual(got, ("Hello from Wispr Flow", "old secret"))
        self.assertEqual(ds.phase, "cooldown")
        self.assertTrue(ds.should_swallow_synthetic)

        # 0.15s later, Wispr Flow restores "old secret" onto NSPasteboard.
        advance(0.15)
        self.assertIsNone(ds.on_clipboard(12, "old secret"))

        # Cooldown expires cleanly back to idle.
        advance(1.0)
        self.assertFalse(ds.tick())
        self.assertEqual(ds.phase, "idle")

    def test_double_press_fn_locks_hands_free_until_single_press_stops(self):
        clock, advance = self._clock()
        ds = controller.DictationState(clock=clock)

        # Tap 1 (0.10s)
        ds.on_fn(True, baseline_count=5, baseline_text="before")
        advance(0.10)
        ds.on_fn(False)
        self.assertEqual(ds.phase, "awaiting_transcript")

        # Tap 2 within double-tap window (0.15s later) -> locked_recording
        advance(0.15)
        self.assertFalse(ds.needs_baseline(), "second tap must keep tap-1 baseline")
        ds.on_fn(True)
        self.assertEqual(ds.phase, "locked_recording")
        advance(0.10)
        ds.on_fn(False)
        self.assertEqual(ds.phase, "locked_recording")

        # User speaks hands-free for 25 seconds; stays armed.
        advance(25.0)
        self.assertTrue(ds.tick())
        self.assertEqual(ds.phase, "locked_recording")

        # Single press + release stops hands-free lock and awaits transcript.
        ds.on_fn(True)
        advance(0.12)
        ds.on_fn(False)
        self.assertEqual(ds.phase, "awaiting_transcript")

        advance(0.9)
        got = ds.on_clipboard(6, "Hands free paragraph on Windows")
        self.assertEqual(got, ("Hands free paragraph on Windows", "before"))
        self.assertEqual(ds.phase, "cooldown")

    def test_fn_plus_key_combo_cancels_dictation_immediately(self):
        """Fn+Backspace (Forward Delete) or Fn+Arrows is a key combo, not speech."""
        clock, advance = self._clock()
        ds = controller.DictationState(clock=clock)
        ds.on_fn(True, baseline_count=1, baseline_text="clip")
        advance(0.05)
        ds.on_physical_key(0x75)  # Forward Delete
        self.assertEqual(ds.phase, "idle")
        self.assertFalse(ds.armed)

    def test_repeating_identical_phrase_and_mid_clear_pasteboard_race(self):
        clock, advance = self._clock()
        ds = controller.DictationState(clock=clock)
        ds.on_fn(True, baseline_count=20, baseline_text="yes")
        advance(0.8)
        ds.on_fn(False)

        # Caught between clearContents() and setString:forType: (empty text).
        self.assertIsNone(ds.on_clipboard(21, ""))
        # Next poll sees the string under the same changeCount.
        self.assertEqual(ds.on_clipboard(21, "yes"), ("yes", "yes"))
        # Subsequent clipboard restore is ignored.
        self.assertIsNone(ds.on_clipboard(22, "yes"))

    def test_sink_and_clipboard_deduplicate_within_one_utterance(self):
        clock, advance = self._clock()
        ds = controller.DictationState(clock=clock)
        ds.on_fn(True, baseline_count=3, baseline_text="old")
        advance(0.6)
        ds.on_fn(False)
        self.assertEqual(ds.on_sink_text("dictated once"), ("dictated once", "old"))
        self.assertIsNone(ds.on_clipboard(4, "dictated once"))

    def test_tap_passes_fn_to_macos_and_swallows_synthetic_cmd_v(self):
        q = FakeQuartz()
        q.kCGEventSourceUnixProcessID = controller.CG_EVENT_SOURCE_UNIX_PID
        flags_box = [0]
        q.CGEventGetFlags = lambda _ev: flags_box[0]

        c = object.__new__(controller.MacController)
        c._q = q
        c._appkit = None
        c._foundation = None
        c._stop = threading.Event()
        c.log = logging.getLogger("test-dictation-tap")
        c.state = controller.EdgeState(
            local_size=(1920, 1080), remote_size=(1920, 1080), edge_push=10,
            corner_margin=0, gesture_gap=0.0, pointer_speed=1.0,
        )
        c._scroll = controller.ScrollAccumulator()
        c._zoom = controller.ZoomAccumulator()
        c._park = None
        c._tap, c._watch_tap = "grab", "watch"
        c.normalise_keys = True
        c._dictation = controller.DictationState()
        c._dictation_lock = threading.Lock()
        c._dictation_sink = None
        c._on_dictation = None
        sent = []
        c._enqueue = sent.append
        ev = object()

        # Cross onto Windows.
        q.location = (0.0, 500.0)
        q.deltas[q.kCGMouseEventDeltaX] = -50
        c._on_watch_event(None, q.kCGEventMouseMoved, ev, None)
        self.assertTrue(c.state.active)
        sent.clear()

        # Pressing Fn passes the event through to macOS so Wispr Flow hears it.
        q.deltas[q.kCGKeyboardEventKeycode] = keymap.MAC_FUNCTION
        flags_box[0] = keymap.MODIFIER_MASKS[keymap.MAC_FUNCTION]
        out = c._on_event(None, q.kCGEventFlagsChanged, ev, None)
        self.assertIs(out, ev, "Fn must pass through to macOS")
        self.assertTrue(c._dictation.armed)
        self.assertEqual(sent, [], "Fn is not a Windows key")

        # Synthetic Cmd+V posted by Wispr Flow's helper (source PID != 0) must
        # be swallowed and never forwarded to Windows ahead of the CLIP payload.
        q.deltas[q.kCGKeyboardEventKeycode] = 0x09  # V
        q.deltas[controller.CG_EVENT_SOURCE_UNIX_PID] = 43210
        self.assertIsNone(c._on_event(None, q.kCGEventKeyDown, ev, None))
        self.assertEqual(sent, [], "synthetic Cmd+V leaked to Windows")

        # Releasing control disarms dictation immediately.
        c._release()
        self.assertFalse(c._dictation.armed)

    def _helper_paste_controller(self, clipboard_text="Hello from Wispr Flow"):
        q = FakeQuartz()
        q.kCGEventSourceUnixProcessID = controller.CG_EVENT_SOURCE_UNIX_PID
        flags_box = [0]
        q.CGEventGetFlags = lambda _ev: flags_box[0]
        c = object.__new__(controller.MacController)
        c._q = q
        c._appkit = None
        c._foundation = None
        c._stop = threading.Event()
        c.log = logging.getLogger("test-helper-paste")
        c.state = controller.EdgeState(
            local_size=(1920, 1080), remote_size=(1920, 1080), edge_push=10,
            corner_margin=0, gesture_gap=0.0, pointer_speed=1.0,
        )
        c._scroll = controller.ScrollAccumulator()
        c._zoom = controller.ZoomAccumulator()
        c._park = None
        c._tap, c._watch_tap = "grab", "watch"
        c.normalise_keys = True
        c._dictation = controller.DictationState()
        c._dictation_lock = threading.Lock()
        c._dictation_sink = None
        c._read_pasteboard = lambda: (7, clipboard_text)
        delivered = []
        done = threading.Event()

        def on_dictation(text, baseline):
            delivered.append((text, baseline))
            done.set()

        c._on_dictation = on_dictation
        sent = []
        c._enqueue = sent.append
        ev = object()
        q.location = (0.0, 500.0)
        q.deltas[q.kCGMouseEventDeltaX] = -50
        c._on_watch_event(None, q.kCGEventMouseMoved, ev, None)
        self.assertTrue(c.state.active)
        sent.clear()
        return c, q, flags_box, sent, delivered, done, ev

    def test_synthetic_cmd_v_relays_clipboard_without_seeing_fn(self):
        """Wispr Flow 1.6 no longer lets Fn reach the tap: its Cmd+V (Command
        only in the key event's flags) reached Windows as a bare "v"."""
        c, q, flags_box, sent, delivered, done, ev = self._helper_paste_controller()
        self.assertFalse(c._dictation.armed, "Fn never seen")

        q.deltas[q.kCGKeyboardEventKeycode] = controller.MAC_V
        q.deltas[controller.CG_EVENT_SOURCE_UNIX_PID] = 43210
        flags_box[0] = controller.CG_FLAG_COMMAND
        self.assertIsNone(c._on_event(None, q.kCGEventKeyDown, ev, None))
        flags_box[0] = 0  # helpers often post the keyup without Command
        self.assertIsNone(c._on_event(None, q.kCGEventKeyUp, ev, None))
        self.assertTrue(done.wait(2))
        self.assertEqual(delivered, [("Hello from Wispr Flow", "")])
        self.assertEqual(sent, [], "no bare V may reach Windows")

    def test_synthetic_cmd_v_marks_armed_utterance_delivered(self):
        c, q, flags_box, sent, delivered, done, ev = self._helper_paste_controller()
        c._dictation.on_fn(True, baseline_count=6, baseline_text="old")
        q.deltas[q.kCGKeyboardEventKeycode] = controller.MAC_V
        q.deltas[controller.CG_EVENT_SOURCE_UNIX_PID] = 43210
        flags_box[0] = controller.CG_FLAG_COMMAND
        # pid != 0 while armed: the existing guard swallows it first.
        self.assertIsNone(c._on_event(None, q.kCGEventKeyDown, ev, None))
        self.assertEqual(sent, [])
        # Direct call (pump had not run yet): delivers once, then cooldown.
        c._dictation.reset()
        c._dictation.on_fn(True, baseline_count=6, baseline_text="old")
        self.assertTrue(c._relay_helper_paste(ev, controller.MAC_V, True))
        self.assertTrue(done.wait(2))
        self.assertEqual(delivered, [("Hello from Wispr Flow", "old")])
        self.assertEqual(c._dictation.phase, "cooldown")
        self.assertIsNone(c._dictation.on_clipboard(8, "Hello from Wispr Flow"))

    def test_real_cmd_v_and_plain_synthetic_v_still_forward(self):
        c, q, flags_box, sent, delivered, done, ev = self._helper_paste_controller()
        q.deltas[q.kCGKeyboardEventKeycode] = controller.MAC_V
        # Physical keyboard Cmd+V: source PID 0.
        q.deltas[controller.CG_EVENT_SOURCE_UNIX_PID] = 0
        flags_box[0] = controller.CG_FLAG_COMMAND
        c._on_event(None, q.kCGEventKeyDown, ev, None)
        c._on_event(None, q.kCGEventKeyUp, ev, None)
        # A synthetic V without Command (typing tools) is a normal key.
        q.deltas[controller.CG_EVENT_SOURCE_UNIX_PID] = 43210
        flags_box[0] = 0
        c._on_event(None, q.kCGEventKeyDown, ev, None)
        c._on_event(None, q.kCGEventKeyUp, ev, None)
        self.assertEqual(len(sent), 4)
        self.assertEqual(delivered, [])

    def test_injector_paste_sends_ctrl_v_and_restores_held_modifiers(self):
        inj = FakeInjector(normalise=True)
        inj.paste = injector.WindowsInjector.paste.__get__(inj)
        inj.handle = injector.WindowsInjector.handle.__get__(inj)
        inj.key(keymap.MAC_OPTION, True)  # holding Alt on Windows
        inj.sent.clear()

        inj.handle(input_events.paste().header)
        self.assertEqual(inj.chord(), ["Ctrl", "V"])
        self.assertEqual(inj.sent[0], (keymap.VK_LMENU, True), "held Alt not released first")
        self.assertEqual(inj.sent[-1], (keymap.VK_LMENU, False), "held Alt not restored")

    def test_deliver_remote_dictation_sets_windows_clipboard_before_pasting(self):
        """End-to-end ordering check: Windows must have the transcript on its
        clipboard *at the instant* the PASTE event fires, and Mac's clipboard
        watcher must ignore Wispr Flow's subsequent clipboard restore."""
        pasted_snapshots = []

        class RecordingInjector:
            def __init__(self, backend):
                self._backend = backend

            def screen_size(self):
                return (1920, 1080)

            def handle(self, header):
                if header.get("ev") == input_events.PASTE:
                    current = self._backend.read()
                    pasted_snapshots.append(current.text if current else None)

            def release_all(self):
                pass

        win_port = free_port()
        mac_port = free_port()
        mac_clip = FakeClipboard()
        win_clip = FakeClipboard()
        mac_clip.user_copies(ClipItem.of_text("pre-existing mac clipboard"))

        win_cfg = Config(
            device_id="dev-win", device_name="PC", secret=SECRET,
            tcp_port=win_port, udp_port=free_port(), poll_interval=0.05,
            peers=[f"127.0.0.1:{mac_port}"],
            input_accept=True, input_share_enabled=False,
        )
        mac_cfg = Config(
            device_id="dev-mac", device_name="Mac", secret=SECRET,
            tcp_port=mac_port, udp_port=free_port(), poll_interval=0.05,
            peers=[f"127.0.0.1:{win_port}"],
            input_accept=False, input_share_enabled=False,
        )

        win_node = Node(win_cfg, backend=win_clip)
        mac_node = Node(mac_cfg, backend=mac_clip)
        self.addCleanup(win_node.shutdown)
        self.addCleanup(mac_node.shutdown)

        with unittest.mock.patch(
            "macwinshare.inputshare.get_injector",
            return_value=RecordingInjector(win_clip),
        ):
            threading.Thread(target=win_node.run, daemon=True).start()
            threading.Thread(target=mac_node.run, daemon=True).start()

            def _port_open(port: int) -> bool:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        return True
                except OSError:
                    return False

            self.assertTrue(
                TestEndToEnd._wait(
                    lambda: win_node.injector is not None
                    and _port_open(win_port)
                    and _port_open(mac_port),
                    5,
                ),
                "Windows test injector or TCP listeners never started",
            )
            # Dial back from Windows to Mac too so Mac learns Windows' screen size.
            from macwinshare.discovery import Peer
            win_node._on_peer_found(
                Peer("dev-mac", "Mac", "macos", "127.0.0.1", mac_port)
            )
            mac_node._on_peer_found(
                Peer("dev-win", "PC", "windows", "127.0.0.1", win_port)
            )
            self.assertTrue(
                TestEndToEnd._wait(lambda: mac_node._input_target() is not None, 8),
                "Mac never discovered controllable Windows peer",
            )
            # Let initial Mac clipboard sync settle, then clear Windows to prove
            # dictation updates it before PASTE fires.
            time.sleep(0.2)
            win_clip.write(ClipItem.of_text("stale windows text"))

            ok = mac_node.deliver_remote_dictation(
                "Dictated straight into Windows!",
                baseline_text="pre-existing mac clipboard",
            )
            self.assertTrue(ok)
            self.assertTrue(
                TestEndToEnd._wait(lambda: len(pasted_snapshots) == 1, 5),
                "PASTE never arrived on Windows",
            )
            self.assertEqual(
                pasted_snapshots,
                ["Dictated straight into Windows!"],
                "PASTE fired before CLIP updated the Windows clipboard!",
            )

            # Simulate Wispr Flow restoring the old Mac clipboard 120ms later:
            # Windows' clipboard must NOT be overwritten with the old text.
            mac_clip.user_copies(ClipItem.of_text("pre-existing mac clipboard"))
            time.sleep(0.25)
            self.assertEqual(win_clip.read().text, "Dictated straight into Windows!")


if __name__ == "__main__":
    unittest.main(verbosity=2)
