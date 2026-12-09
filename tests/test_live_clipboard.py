#!/usr/bin/env python3
"""Exercises the REAL system clipboard on whichever platform you run it.

Skipped by default, because it writes to your actual clipboard. It saves the
current contents first and restores them afterwards, but if it were to crash
mid-run your clipboard would be left holding test data.

    # macOS
    MACWINSHARE_LIVE_TESTS=1 python3 tests/test_live_clipboard.py

    # Windows PowerShell
    $env:MACWINSHARE_LIVE_TESTS=1; python tests\\test_live_clipboard.py

This is the test to run on the Mac after installing: it proves NSPasteboard
text, image and file handling all work before you rely on the daemon.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from macwinshare import imageutil  # noqa: E402
from macwinshare.clipboard import get_backend  # noqa: E402
from macwinshare.clipboard.base import ClipItem  # noqa: E402
from macwinshare.util import current_platform, setup_logging  # noqa: E402

setup_logging(verbose=False, to_stderr=False)

ENABLED = os.environ.get("MACWINSHARE_LIVE_TESTS") == "1"
SKIP_REASON = "set MACWINSHARE_LIVE_TESTS=1 to run tests against the real clipboard"


@unittest.skipUnless(ENABLED, SKIP_REASON)
class TestLiveClipboard(unittest.TestCase):
    """Each test restores whatever was on the clipboard when it started."""

    def setUp(self):
        self.backend = get_backend()
        self.saved = self.backend.read()
        self.addCleanup(self._restore)

    def _restore(self):
        if self.saved is not None and not self.saved.is_empty():
            try:
                self.backend.write(self.saved)
            except Exception as exc:  # pragma: no cover
                print(f"\nWARNING: could not restore your clipboard: {exc}", file=sys.stderr)

    def test_text_round_trip(self):
        payload = "Round trip ✅ 日本語\nsecond line\ttabbed"
        self.backend.write(ClipItem.of_text(payload))
        got = self.backend.read()
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "text")
        self.assertEqual(got.text, payload)

    def test_change_counter_moves_on_write(self):
        before = self.backend.change_counter()
        self.backend.write(ClipItem.of_text("counter probe"))
        self.assertNotEqual(self.backend.change_counter(), before)

    def test_fingerprint_survives_the_round_trip(self):
        """If this fails, echo suppression breaks and the two devices will loop."""
        item = ClipItem.of_text("fingerprint stability")
        self.backend.write(item)
        got = self.backend.read()
        self.assertEqual(item.fingerprint(), got.fingerprint())

    def test_image_round_trip(self):
        if self.backend.name == "macos-textonly":
            self.skipTest("PyObjC is not installed, so images cannot be handled")
        pixels = bytearray()
        for y in range(8):
            for x in range(8):
                pixels += bytes([(x * 30) % 256, (y * 30) % 256, 128, 255])
        png = imageutil.rgba_to_png(8, 8, bytes(pixels))

        self.backend.write(ClipItem.of_image(png))
        got = self.backend.read()
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "image", "an image did not come back as an image")

        w, h, rgba = imageutil.png_to_rgba(got.image_png)
        self.assertEqual((w, h), (8, 8))
        self.assertEqual(rgba, bytes(pixels), "pixels changed on the round trip")

    def test_image_publishes_a_dib_on_windows(self):
        """Classic Windows apps paste DIB, not PNG, so both must be present."""
        if current_platform() != "windows":
            self.skipTest("Windows only")
        from macwinshare.clipboard.win32 import CF_DIB, _Clipboard, user32

        png = imageutil.rgba_to_png(4, 4, bytes([200, 100, 50, 255] * 16))
        self.backend.write(ClipItem.of_image(png))
        with _Clipboard():
            self.assertTrue(user32.IsClipboardFormatAvailable(CF_DIB))

    def test_files_round_trip(self):
        if self.backend.name == "macos-textonly":
            self.skipTest("PyObjC is not installed, so files cannot be handled")
        tmp = Path(tempfile.mkdtemp(prefix="mws-live-"))
        first = tmp / "alpha.txt"
        first.write_text("alpha", encoding="utf-8")
        second = tmp / "beta.bin"
        second.write_bytes(bytes(range(64)))

        self.backend.write(ClipItem.of_files([first, second]))
        got = self.backend.read()
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "files", "files did not come back as files")
        self.assertEqual({p.name for p in got.files}, {"alpha.txt", "beta.bin"})
        for path in got.files:
            self.assertTrue(path.exists(), f"{path} does not exist")

    def test_file_fingerprint_survives_the_round_trip(self):
        if self.backend.name == "macos-textonly":
            self.skipTest("PyObjC is not installed, so files cannot be handled")
        tmp = Path(tempfile.mkdtemp(prefix="mws-live-"))
        target = tmp / "single.txt"
        target.write_text("just one", encoding="utf-8")

        item = ClipItem.of_files([target])
        self.backend.write(item)
        self.assertEqual(item.fingerprint(), self.backend.read().fingerprint())


if __name__ == "__main__":
    if not ENABLED:
        print(f"Live clipboard tests are off. {SKIP_REASON}.")
    unittest.main(verbosity=2)
