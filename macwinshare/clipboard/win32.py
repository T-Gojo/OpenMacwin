"""Windows clipboard access through the Win32 API via ctypes.

No third-party packages: user32/kernel32/shell32 give us everything, including
CF_HDROP so that pasting files into Explorer works the way it does natively.
"""

from __future__ import annotations

import ctypes
import struct
import time
from ctypes import wintypes
from pathlib import Path

from .. import imageutil
from ..util import logger
from .base import ClipboardBackend, ClipItem

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

CF_TEXT = 1
CF_DIB = 8
CF_DIBV5 = 17
CF_UNICODETEXT = 13
CF_HDROP = 15

GMEM_MOVEABLE = 0x0002
DROPEFFECT_COPY = 1

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wintypes.UINT

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
shell32.DragQueryFileW.restype = wintypes.UINT


class DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


class _Clipboard:
    """Context manager around OpenClipboard/CloseClipboard.

    The clipboard is a single global lock; another process holding it makes
    OpenClipboard fail, so retry briefly before giving up.
    """

    def __init__(self, retries: int = 12, delay: float = 0.02) -> None:
        self.retries = retries
        self.delay = delay
        self.opened = False

    def __enter__(self) -> "_Clipboard":
        for attempt in range(self.retries):
            if user32.OpenClipboard(None):
                self.opened = True
                return self
            time.sleep(self.delay * (attempt + 1))
        raise OSError(
            f"could not open the Windows clipboard (error {ctypes.get_last_error()}); "
            "another application is holding it"
        )

    def __exit__(self, *exc) -> None:
        if self.opened:
            user32.CloseClipboard()
            self.opened = False


def _read_handle(fmt: int) -> bytes | None:
    """Copy the bytes behind a clipboard handle. Must be called with it open."""
    handle = user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = kernel32.GlobalSize(handle)
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        kernel32.GlobalUnlock(handle)


def _alloc(data: bytes) -> wintypes.HGLOBAL:
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise MemoryError("GlobalAlloc failed")
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        raise MemoryError("GlobalLock failed")
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


def _publish(fmt: int, data: bytes) -> None:
    """SetClipboardData takes ownership of the handle on success."""
    handle = _alloc(data)
    if not user32.SetClipboardData(fmt, handle):
        kernel32.GlobalFree(handle)
        raise OSError(f"SetClipboardData({fmt}) failed: {ctypes.get_last_error()}")


def _read_hdrop() -> list[Path]:
    handle = user32.GetClipboardData(CF_HDROP)
    if not handle:
        return []
    count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
    paths: list[Path] = []
    for i in range(count):
        needed = shell32.DragQueryFileW(handle, i, None, 0)
        buf = ctypes.create_unicode_buffer(needed + 1)
        if shell32.DragQueryFileW(handle, i, buf, needed + 1):
            paths.append(Path(buf.value))
    return paths


def _build_dropfiles(paths: list[Path]) -> bytes:
    listing = "".join(f"{p}\0" for p in paths) + "\0"  # double-NUL terminated
    header = DROPFILES()
    header.pFiles = ctypes.sizeof(DROPFILES)
    header.pt.x = 0
    header.pt.y = 0
    header.fNC = False
    header.fWide = True
    return bytes(header) + listing.encode("utf-16-le")


class WindowsClipboard(ClipboardBackend):
    name = "windows"

    def __init__(self) -> None:
        self.cf_png = user32.RegisterClipboardFormatW("PNG")
        self.cf_drop_effect = user32.RegisterClipboardFormatW("Preferred DropEffect")

    def change_counter(self) -> int:
        return int(user32.GetClipboardSequenceNumber())

    # -- read --------------------------------------------------------------

    def read(self) -> ClipItem | None:
        log = logger()
        with _Clipboard():
            # Files first: an Explorer copy also carries a text form of the path,
            # and the files are what the user meant.
            if user32.IsClipboardFormatAvailable(CF_HDROP):
                paths = [p for p in _read_hdrop() if p.exists()]
                if paths:
                    return ClipItem.of_files(paths)

            if self.cf_png and user32.IsClipboardFormatAvailable(self.cf_png):
                png = _read_handle(self.cf_png)
                if png and png.startswith(imageutil.PNG_SIGNATURE):
                    return ClipItem.of_image(png)

            for fmt in (CF_DIBV5, CF_DIB):
                if user32.IsClipboardFormatAvailable(fmt):
                    dib = _read_handle(fmt)
                    if dib:
                        try:
                            return ClipItem.of_image(imageutil.dib_to_png(dib))
                        except imageutil.ImageError as exc:
                            log.warning("could not convert clipboard image: %s", exc)
                            break

            if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                raw = _read_handle(CF_UNICODETEXT)
                if raw:
                    text = raw.decode("utf-16-le", "replace").split("\0", 1)[0]
                    return ClipItem.of_text(text)

            if user32.IsClipboardFormatAvailable(CF_TEXT):
                raw = _read_handle(CF_TEXT)
                if raw:
                    text = raw.split(b"\0", 1)[0].decode("mbcs", "replace")
                    return ClipItem.of_text(text)

        return None

    # -- write -------------------------------------------------------------

    def write(self, item: ClipItem) -> None:
        log = logger()
        with _Clipboard():
            if not user32.EmptyClipboard():
                raise OSError(f"EmptyClipboard failed: {ctypes.get_last_error()}")

            if item.kind == "text":
                data = item.text.encode("utf-16-le") + b"\0\0"
                _publish(CF_UNICODETEXT, data)

            elif item.kind == "image":
                published = False
                if self.cf_png:
                    _publish(self.cf_png, item.image_png)
                    published = True
                try:
                    _publish(CF_DIB, imageutil.png_to_dib24(item.image_png))
                    published = True
                except (imageutil.ImageError, MemoryError) as exc:
                    # PNG alone still pastes into browsers, Office and Slack.
                    log.warning("could not build DIB for clipboard image: %s", exc)
                if not published:
                    raise OSError("no usable image format could be published")

            elif item.kind == "files":
                paths = [p for p in item.files if p.exists()]
                if not paths:
                    raise OSError("no existing files to publish")
                _publish(CF_HDROP, _build_dropfiles(paths))
                if self.cf_drop_effect:
                    # Say "copy" explicitly. Left unset, Explorer may treat the
                    # paste as a move and delete our copy out of Received.
                    _publish(self.cf_drop_effect, struct.pack("<I", DROPEFFECT_COPY))
                # A text fallback so the paths can be pasted into a text field.
                text = "\r\n".join(str(p) for p in paths)
                _publish(CF_UNICODETEXT, text.encode("utf-16-le") + b"\0\0")

            else:
                raise ValueError(f"unknown clipboard kind {item.kind!r}")
