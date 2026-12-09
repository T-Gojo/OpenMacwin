"""The Linux controlled side: replay mouse and keyboard events via xdotool.

Allows any Primary controller (Mac or Windows) to drive a Linux desktop over
X11 (or XWayland) using `xdotool` when installed. Pure helper functions keep
key translation and coordinate clamping unit-testable on every platform.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Callable

from ..util import logger
from . import events, keymap
from .displays import DisplayInfo, resolve_display

#: Canonical macOS keycode -> X11 keysym name accepted by `xdotool`.
MAC_TO_X11_KEYSYM: dict[int, str] = {
    # Letters
    0x00: "a", 0x0B: "b", 0x08: "c", 0x02: "d", 0x0E: "e", 0x03: "f",
    0x05: "g", 0x04: "h", 0x22: "i", 0x26: "j", 0x28: "k", 0x25: "l",
    0x2E: "m", 0x2D: "n", 0x1F: "o", 0x23: "p", 0x0C: "q", 0x0F: "r",
    0x01: "s", 0x11: "t", 0x20: "u", 0x09: "v", 0x0D: "w", 0x07: "x",
    0x10: "y", 0x06: "z",
    # Digits
    0x1D: "0", 0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4",
    0x17: "5", 0x16: "6", 0x1A: "7", 0x1C: "8", 0x19: "9",
    # Controls & navigation
    0x24: "Return", 0x30: "Tab", 0x31: "space", 0x33: "BackSpace",
    0x35: "Escape", 0x75: "Delete", 0x73: "Home", 0x77: "End",
    0x74: "Page_Up", 0x79: "Page_Down",
    0x7B: "Left", 0x7C: "Right", 0x7D: "Down", 0x7E: "Up",
    # Modifiers (Cmd maps to Control on Linux, matching Windows ergonomics)
    keymap.MAC_COMMAND: "Control_L",
    keymap.MAC_RIGHT_COMMAND: "Control_R",
    keymap.MAC_CONTROL: "Control_R",
    keymap.MAC_RIGHT_CONTROL: "Control_R",
    keymap.MAC_SHIFT: "Shift_L",
    keymap.MAC_RIGHT_SHIFT: "Shift_R",
    keymap.MAC_OPTION: "Alt_L",
    keymap.MAC_RIGHT_OPTION: "Alt_R",
    keymap.MAC_CAPSLOCK: "Caps_Lock",
    # Punctuation
    0x1B: "minus", 0x18: "equal", 0x21: "bracketleft", 0x1E: "bracketright",
    0x2A: "backslash", 0x29: "semicolon", 0x27: "apostrophe", 0x2B: "comma",
    0x2F: "period", 0x2C: "slash", 0x32: "grave",
    # Function keys
    0x7A: "F1", 0x78: "F2", 0x63: "F3", 0x76: "F4", 0x60: "F5", 0x61: "F6",
    0x62: "F7", 0x64: "F8", 0x65: "F9", 0x6D: "F10", 0x67: "F11", 0x6F: "F12",
}


def to_x11_keysym(mac_keycode: int) -> str | None:
    return MAC_TO_X11_KEYSYM.get(int(mac_keycode))


class LinuxInjector:
    """Replays forwarded `INPUT` messages on Linux using `xdotool`."""

    def __init__(
        self,
        display_id: str = "",
        _runner: Callable[[list[str]], None] | None = None,
    ) -> None:
        if _runner is None:
            self._bin = shutil.which("xdotool")
            if not self._bin:
                raise RuntimeError(
                    "Linux remote control requires 'xdotool' (install with: sudo apt install xdotool)"
                )
            self._runner = self._run_cmd
        else:
            self._bin = "xdotool"
            self._runner = _runner
        self._log = logger()
        self._display_id = display_id
        self._origin = (0, 0)
        self._size = (1920, 1080)
        self._held_keys: set[str] = set()
        self._held_buttons: set[int] = set()
        self.refresh_display()

    def _run_cmd(self, args: list[str]) -> None:
        subprocess.run(
            [self._bin, *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            check=False,
        )

    def set_display(self, display_id: str) -> tuple[int, int]:
        self._display_id = display_id or ""
        return self.refresh_display()

    def refresh_display(self) -> tuple[int, int]:
        disp: DisplayInfo | None = resolve_display(self._display_id)
        if disp is not None:
            self._origin = (disp.x, disp.y)
            self._size = (disp.width, disp.height)
        return self._size

    def screen_size(self) -> tuple[int, int]:
        return self.refresh_display()

    def move(self, x: int, y: int) -> None:
        cx = self._origin[0] + min(max(int(x), 0), max(0, self._size[0] - 1))
        cy = self._origin[1] + min(max(int(y), 0), max(0, self._size[1] - 1))
        self._runner(["mousemove", "--sync", str(cx), str(cy)])

    def button(self, which: int, down: bool) -> None:
        # X11 button numbering: 1=left, 2=middle, 3=right
        x_btn = {events.BUTTON_LEFT: 1, events.BUTTON_RIGHT: 3, events.BUTTON_MIDDLE: 2}.get(
            which, 1
        )
        if down:
            self._held_buttons.add(x_btn)
            self._runner(["mousedown", str(x_btn)])
        else:
            self._held_buttons.discard(x_btn)
            self._runner(["mouseup", str(x_btn)])

    def wheel(self, dx: int, dy: int) -> None:
        if dy:
            btn = "4" if dy > 0 else "5"
            self._runner(["click", "--repeat", str(min(abs(int(dy)), 20)), btn])
        if dx:
            btn = "7" if dx > 0 else "6"
            self._runner(["click", "--repeat", str(min(abs(int(dx)), 20)), btn])

    def key(self, mac_keycode: int, down: bool) -> None:
        sym = to_x11_keysym(mac_keycode)
        if not sym:
            return
        if down:
            self._held_keys.add(sym)
            self._runner(["keydown", sym])
        else:
            self._held_keys.discard(sym)
            self._runner(["keyup", sym])

    def zoom(self, notches: int) -> None:
        steps = int(notches)
        if not steps:
            return
        btn = "4" if steps > 0 else "5"
        self._runner(["keydown", "Control_L"])
        try:
            self._runner(["click", "--repeat", str(min(abs(steps), 10)), btn])
        finally:
            self._runner(["keyup", "Control_L"])

    def paste(self) -> None:
        self.release_all()
        self._runner(["key", "--clearmodifiers", "ctrl+v"])

    def release_all(self) -> None:
        for sym in list(self._held_keys):
            self._held_keys.discard(sym)
            try:
                self._runner(["keyup", sym])
            except Exception:
                pass
        for x_btn in list(self._held_buttons):
            self._held_buttons.discard(x_btn)
            try:
                self._runner(["mouseup", str(x_btn)])
            except Exception:
                pass

    def handle(self, header: dict) -> None:
        """Apply one input event. `header` is the INPUT message's JSON header."""
        ev = header.get("ev")
        if ev == events.MOVE:
            self.move(header.get("x", 0), header.get("y", 0))
        elif ev == events.ENTER:
            self.refresh_display()
            self.move(header.get("x", 0), header.get("y", 0))
        elif ev == events.LEAVE:
            self.release_all()
        elif ev == events.BUTTON:
            self.button(int(header.get("b", events.BUTTON_LEFT)), bool(header.get("d", False)))
        elif ev == events.WHEEL:
            self.wheel(int(header.get("dx", 0)), int(header.get("dy", 0)))
        elif ev == events.ZOOM:
            self.zoom(int(header.get("n", 0)))
        elif ev == events.KEY:
            k = header.get("k")
            if k is not None:
                self.key(int(k), bool(header.get("d", False)))
        elif ev == events.PASTE:
            self.paste()

    def apply(self, msg) -> None:
        self.handle(msg.header if hasattr(msg, "header") else dict(msg))
