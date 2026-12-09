"""Clipboard backend selection."""

from __future__ import annotations

from ..util import current_platform
from .base import ClipboardBackend, ClipItem

__all__ = ["ClipItem", "ClipboardBackend", "get_backend"]


def get_backend() -> ClipboardBackend:
    """Return the clipboard backend for this OS."""
    plat = current_platform()

    if plat == "windows":
        from .win32 import WindowsClipboard

        return WindowsClipboard()

    if plat == "macos":
        from .macos import MacPasteboard, MacTextOnlyClipboard

        try:
            return MacPasteboard()
        except ImportError:
            return MacTextOnlyClipboard()

    if plat == "linux":
        from .linux import LinuxClipboard

        return LinuxClipboard()

    raise RuntimeError(
        f"MacWinShare supports macOS, Windows and Linux; this looks like {plat!r}."
    )
