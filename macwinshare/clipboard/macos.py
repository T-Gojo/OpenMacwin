"""macOS clipboard access.

Preferred path is NSPasteboard through PyObjC, which gives text, images and file
URLs, plus the cheap `changeCount` we poll. If PyObjC is not installed we fall
back to pbcopy/pbpaste, which can only carry text.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..util import logger
from .base import ClipboardBackend, ClipItem

#: Pasteboard flavours a password manager may use to mark a copied secret.
#:
#: These are a hint to clipboard *history* tools not to archive the value. They
#: are not a request to block sharing, and nothing here treats them as one - a
#: copy is a copy. They are listed only as a fallback for reading, because an app
#: that publishes one of these *without* ordinary plain text would otherwise look
#: like an empty clipboard.
CONCEALED_TEXT_TYPES = (
    "org.nspasteboard.ConcealedType",
    "org.nspasteboard.source.ConcealedType",
)

NS_PNG_FILE_TYPE = 4  # NSBitmapImageFileTypePNG


def _load_appkit():
    try:
        import AppKit  # noqa: PLC0415
        import Foundation  # noqa: PLC0415

        return AppKit, Foundation
    except ImportError:
        return None, None


def _nsdata_to_bytes(data) -> bytes:
    if data is None:
        return b""
    try:
        return data.bytes().tobytes()
    except AttributeError:
        return bytes(data)


class MacPasteboard(ClipboardBackend):
    """Full-fidelity backend built on NSPasteboard."""

    name = "macos"

    def __init__(self) -> None:
        self.AppKit, self.Foundation = _load_appkit()
        if self.AppKit is None:
            raise ImportError("PyObjC (pyobjc-framework-Cocoa) is not installed")
        self.pb = self.AppKit.NSPasteboard.generalPasteboard()

    def change_counter(self) -> int:
        return int(self.pb.changeCount())

    # -- read --------------------------------------------------------------

    def _read_files(self) -> list[Path]:
        AppKit, Foundation = self.AppKit, self.Foundation
        options = {AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True}
        urls = self.pb.readObjectsForClasses_options_([Foundation.NSURL], options)
        if not urls:
            return []
        paths = []
        for url in urls:
            path = url.path()
            if path:
                paths.append(Path(str(path)))
        return paths

    def _read_image(self) -> bytes:
        AppKit = self.AppKit
        png = self.pb.dataForType_(AppKit.NSPasteboardTypePNG)
        if png is not None:
            return _nsdata_to_bytes(png)

        tiff = self.pb.dataForType_(AppKit.NSPasteboardTypeTIFF)
        if tiff is None:
            return b""
        rep = AppKit.NSBitmapImageRep.imageRepWithData_(tiff)
        if rep is None:
            return b""
        converted = rep.representationUsingType_properties_(NS_PNG_FILE_TYPE, {})
        return _nsdata_to_bytes(converted)

    def read(self) -> ClipItem | None:
        AppKit = self.AppKit
        types = set(str(t) for t in (self.pb.types() or []))

        # Files win over the text form of their paths that Finder also puts up.
        if "public.file-url" in types or "NSFilenamesPboardType" in types:
            paths = [p for p in self._read_files() if p.exists()]
            if paths:
                return ClipItem.of_files(paths)

        if types & {"public.png", "public.tiff"}:
            png = self._read_image()
            if png:
                return ClipItem.of_image(png)

        text = self.pb.stringForType_(AppKit.NSPasteboardTypeString)
        if text is not None:
            return ClipItem.of_text(str(text))

        # A few apps publish a secret only under the "concealed" flavour, with no
        # ordinary plain text alongside it, which would otherwise read as an empty
        # clipboard and look like the copy silently failed. Most password managers
        # provide both and never reach this line.
        for flavour in CONCEALED_TEXT_TYPES:
            hidden = self.pb.stringForType_(flavour)
            if hidden is not None:
                return ClipItem.of_text(str(hidden))

        return None

    # -- write -------------------------------------------------------------

    def write(self, item: ClipItem) -> None:
        AppKit, Foundation = self.AppKit, self.Foundation
        log = logger()
        self.pb.clearContents()

        if item.kind == "text":
            self.pb.setString_forType_(item.text, AppKit.NSPasteboardTypeString)

        elif item.kind == "image":
            data = Foundation.NSData.dataWithBytes_length_(item.image_png, len(item.image_png))
            self.pb.setData_forType_(data, AppKit.NSPasteboardTypePNG)
            # Some older apps only look for TIFF.
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(data)
            if rep is not None:
                tiff = rep.TIFFRepresentation()
                if tiff is not None:
                    self.pb.setData_forType_(tiff, AppKit.NSPasteboardTypeTIFF)
            else:
                log.warning("could not build a TIFF representation for the image")

        elif item.kind == "files":
            urls = [
                Foundation.NSURL.fileURLWithPath_(str(p)) for p in item.files if p.exists()
            ]
            if not urls:
                raise OSError("no existing files to publish")
            if not self.pb.writeObjects_(urls):
                raise OSError("NSPasteboard.writeObjects failed")

        else:
            raise ValueError(f"unknown clipboard kind {item.kind!r}")


class MacTextOnlyClipboard(ClipboardBackend):
    """pbcopy/pbpaste fallback. Text only - used when PyObjC is missing."""

    name = "macos-textonly"

    def __init__(self) -> None:
        self._counter = 0
        self._last = None
        logger().warning(
            "PyObjC not found - only text will sync on this Mac. "
            "Install full support with: python3 -m pip install pyobjc-framework-Cocoa"
        )

    def _pbpaste(self) -> str:
        try:
            out = subprocess.run(
                ["pbpaste"], capture_output=True, timeout=5, check=False
            )
            return out.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def change_counter(self) -> int:
        current = self._pbpaste()
        if current != self._last:
            self._last = current
            self._counter += 1
        return self._counter

    def read(self) -> ClipItem | None:
        text = self._pbpaste()
        return ClipItem.of_text(text) if text else None

    def write(self, item: ClipItem) -> None:
        if item.kind == "text":
            payload = item.text
        elif item.kind == "files":
            payload = "\n".join(str(p) for p in item.files)
        else:
            raise OSError("images need PyObjC: pip install pyobjc-framework-Cocoa")
        subprocess.run(["pbcopy"], input=payload.encode("utf-8"), check=True, timeout=10)
        self._last = payload
