"""Linux clipboard access, via the standard command line helpers.

There is no single clipboard API on Linux, so we drive whichever helper the
session provides:

    Wayland     wl-copy / wl-paste     (wl-clipboard)
    X11         xclip                  (full: text, images, files)
    X11         xsel                   (text only, last resort)

Two things differ from macOS and Windows and shape this module:

**No change counter.** Neither X11 nor Wayland exposes anything like
``GetClipboardSequenceNumber`` or ``NSPasteboard.changeCount``, so there is no
cheap "did it change?" question to ask. We hash the content instead. To keep
that from doubling the work, ``change_counter`` caches the item it read and
``read`` hands back the cache, so one poll costs one fetch rather than two.
Because a poll is real work here, ``poll_interval`` is worth raising on Linux;
the installer sets it to 0.5s.

**One MIME type per write.** ``wl-copy`` and ``xclip`` each become the selection
owner for a single target per invocation, so unlike the Windows backend we
cannot publish PNG and DIB side by side. For files that means picking the
convention the running desktop actually pastes: GNOME reads
``x-special/gnome-copied-files``, everything else reads ``text/uri-list``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..util import logger
from .base import ClipboardBackend, ClipItem

TEXT_MIME = "text/plain;charset=utf-8"
PNG_MIME = "image/png"
URI_LIST_MIME = "text/uri-list"
GNOME_FILES_MIME = "x-special/gnome-copied-files"

# Text targets in descending order of preference.
TEXT_TARGETS = (TEXT_MIME, "text/plain", "UTF8_STRING", "STRING", "TEXT")
IMAGE_TARGETS = (PNG_MIME, "image/bmp", "image/jpeg")

READ_TIMEOUT = 15.0
WRITE_TIMEOUT = 10.0


class ClipboardToolMissing(RuntimeError):
    """No usable clipboard helper is installed."""


def _run(cmd: list[str], data: bytes | None = None, timeout: float = READ_TIMEOUT):
    """Run a helper and collect its output."""
    return subprocess.run(
        cmd,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def _run_detached(cmd: list[str], data: bytes) -> None:
    """Hand `data` to a helper that will fork and keep owning the selection.

    Both wl-copy and xclip daemonise so they can serve the selection to whoever
    pastes later. If we let subprocess capture their stdout, we would sit waiting
    for a pipe that the surviving child never closes, and the daemon would wedge
    on the first copy. Sending their output to /dev/null is what keeps this from
    hanging.
    """
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        proc.communicate(input=data, timeout=WRITE_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise OSError("clipboard helper did not finish in time") from None
    if proc.returncode not in (0, None):
        raise OSError(f"{cmd[0]} exited with status {proc.returncode}")


def _paths_to_uris(paths: list[Path]) -> list[str]:
    return [Path(p).resolve().as_uri() for p in paths]


def _uris_to_paths(blob: bytes) -> list[Path]:
    """Parse a uri-list or gnome-copied-files payload into local paths."""
    paths: list[Path] = []
    for raw in blob.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        # gnome-copied-files leads with an operation verb; uri-list allows "#".
        if not line or line.startswith("#") or line in ("copy", "cut"):
            continue
        if not line.startswith("file://"):
            continue
        parsed = urlparse(line)
        path = Path(unquote(parsed.path))
        if path.exists():
            paths.append(path)
    return paths


def _prefers_gnome_file_format() -> bool:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    desktop += " " + os.environ.get("XDG_SESSION_DESKTOP", "")
    blob = desktop.lower()
    return any(token in blob for token in ("gnome", "unity", "cinnamon", "budgie"))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class _Helper:
    """A command line clipboard tool."""

    name = "helper"
    supports_binary = True

    def list_targets(self) -> list[str]:
        raise NotImplementedError

    def read_target(self, mime: str) -> bytes:
        raise NotImplementedError

    def write_target(self, mime: str, data: bytes) -> None:
        raise NotImplementedError


class WlClipboard(_Helper):
    name = "wl-clipboard"

    def list_targets(self) -> list[str]:
        out = _run(["wl-paste", "--list-types"])
        if out.returncode != 0:
            return []
        return [ln.strip() for ln in out.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]

    def read_target(self, mime: str) -> bytes:
        out = _run(["wl-paste", "--no-newline", "--type", mime])
        return out.stdout if out.returncode == 0 else b""

    def write_target(self, mime: str, data: bytes) -> None:
        _run_detached(["wl-copy", "--type", mime], data)


class XClip(_Helper):
    name = "xclip"

    def list_targets(self) -> list[str]:
        out = _run(["xclip", "-selection", "clipboard", "-o", "-t", "TARGETS"])
        if out.returncode != 0:
            return []
        return [ln.strip() for ln in out.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]

    def read_target(self, mime: str) -> bytes:
        out = _run(["xclip", "-selection", "clipboard", "-o", "-t", mime])
        return out.stdout if out.returncode == 0 else b""

    def write_target(self, mime: str, data: bytes) -> None:
        _run_detached(["xclip", "-selection", "clipboard", "-t", mime, "-i"], data)


class XSel(_Helper):
    """Text-only last resort: xsel has no usable target negotiation."""

    name = "xsel"
    supports_binary = False

    def list_targets(self) -> list[str]:
        return [TEXT_MIME]

    def read_target(self, mime: str) -> bytes:
        if mime not in TEXT_TARGETS:
            return b""
        out = _run(["xsel", "--clipboard", "--output"])
        return out.stdout if out.returncode == 0 else b""

    def write_target(self, mime: str, data: bytes) -> None:
        if mime not in TEXT_TARGETS:
            raise OSError("xsel can only carry text; install xclip or wl-clipboard")
        _run_detached(["xsel", "--clipboard", "--input"], data)


def _session_is_wayland() -> bool:
    if os.environ.get("WAYLAND_DISPLAY"):
        return True
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


def detect_helper() -> _Helper:
    """Pick the best helper for this session, preferring the native one."""
    wayland = shutil.which("wl-copy") and shutil.which("wl-paste")
    xclip = shutil.which("xclip")
    xsel = shutil.which("xsel")

    order: list[_Helper] = []
    if _session_is_wayland():
        if wayland:
            order.append(WlClipboard())
        if xclip:
            order.append(XClip())  # XWayland still serves the X11 clipboard
    else:
        if xclip:
            order.append(XClip())
        if wayland:
            order.append(WlClipboard())
    if xsel:
        order.append(XSel())

    if not order:
        raise ClipboardToolMissing(
            "No clipboard helper found. Install one:\n"
            "  Wayland:  sudo apt install wl-clipboard   (or dnf/pacman)\n"
            "  X11:      sudo apt install xclip"
        )
    return order[0]


# ---------------------------------------------------------------------------
# backend
# ---------------------------------------------------------------------------


class LinuxClipboard(ClipboardBackend):
    """Clipboard backend for X11 and Wayland desktops."""

    def __init__(self, helper: _Helper | None = None) -> None:
        self.helper = helper or detect_helper()
        self.name = f"linux-{self.helper.name}"
        self._counter = 0
        self._last_fingerprint: str | None = None
        self._cached: ClipItem | None = None
        if not self.helper.supports_binary:
            logger().warning(
                "%s can only carry text - install xclip or wl-clipboard for "
                "images and files",
                self.helper.name,
            )

    # -- change detection --------------------------------------------------

    def change_counter(self) -> int:
        """Hash the clipboard and bump a counter when the hash moves.

        Linux gives us no sequence number, so this genuinely reads the
        clipboard. The result is cached for the following `read()`.
        """
        try:
            item = self._fetch()
        except Exception as exc:
            logger().debug("clipboard poll failed: %s", exc)
            return self._counter

        fingerprint = item.fingerprint() if item is not None else ""
        if fingerprint != self._last_fingerprint:
            self._last_fingerprint = fingerprint
            self._cached = item
            self._counter += 1
        return self._counter

    def read(self) -> ClipItem | None:
        if self._cached is not None:
            return self._cached
        item = self._fetch()
        self._cached = item
        return item

    # -- read --------------------------------------------------------------

    def _fetch(self) -> ClipItem | None:
        targets = set(self.helper.list_targets())

        # Files first: file managers also advertise the paths as plain text, and
        # the real files are more useful than their names.
        if self.helper.supports_binary:
            for mime in (GNOME_FILES_MIME, URI_LIST_MIME):
                if mime in targets:
                    paths = _uris_to_paths(self.helper.read_target(mime))
                    if paths:
                        return ClipItem.of_files(paths)

            for mime in IMAGE_TARGETS:
                if mime in targets:
                    data = self.helper.read_target(mime)
                    if not data:
                        continue
                    png = data if mime == PNG_MIME else self._to_png(data)
                    if png:
                        return ClipItem.of_image(png)

        for mime in TEXT_TARGETS:
            if not targets or mime in targets:
                data = self.helper.read_target(mime)
                if data:
                    return ClipItem.of_text(data.decode("utf-8", "replace"))

        return None

    @staticmethod
    def _to_png(data: bytes) -> bytes:
        """Convert a non-PNG clipboard image to PNG, if Pillow is available."""
        from .. import imageutil

        Image = imageutil._pillow()
        if Image is None:
            logger().warning("cannot convert this image without Pillow; skipping")
            return b""
        import io

        try:
            with Image.open(io.BytesIO(data)) as img:
                buf = io.BytesIO()
                img.convert("RGBA").save(buf, format="PNG")
                return buf.getvalue()
        except Exception as exc:
            logger().warning("could not convert clipboard image: %s", exc)
            return b""

    # -- write -------------------------------------------------------------

    def write(self, item: ClipItem) -> None:
        if item.kind == "text":
            self.helper.write_target(TEXT_MIME, item.text.encode("utf-8"))

        elif item.kind == "image":
            if not self.helper.supports_binary:
                raise OSError("images need xclip or wl-clipboard")
            self.helper.write_target(PNG_MIME, item.image_png)

        elif item.kind == "files":
            existing = [p for p in item.files if p.exists()]
            if not existing:
                raise OSError("no existing files to publish")
            if not self.helper.supports_binary:
                raise OSError("files need xclip or wl-clipboard")
            uris = _paths_to_uris(existing)
            if _prefers_gnome_file_format():
                mime = GNOME_FILES_MIME
                payload = ("copy\n" + "\n".join(uris)).encode("utf-8")
            else:
                mime = URI_LIST_MIME
                payload = ("\r\n".join(uris) + "\r\n").encode("utf-8")
            self.helper.write_target(mime, payload)

        else:
            raise ValueError(f"unknown clipboard kind {item.kind!r}")

        # Our own write is the newest clipboard state; record it so the next
        # poll does not report it as a fresh change.
        self._cached = item
        self._last_fingerprint = item.fingerprint()
        self._counter += 1
