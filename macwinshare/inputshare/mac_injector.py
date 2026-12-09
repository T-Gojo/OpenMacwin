"""The macOS controlled side: replay mouse and keyboard events from any Primary.

Allows a Windows PC, another Mac, or any future Primary controller to drive a
macOS display smoothly over the existing encrypted OpenMacwin connection.

Uses Quartz CoreGraphics (`CGEventCreateMouseEvent`, `CGEventCreateKeyboardEvent`,
`CGEventCreateScrollWheelEvent`, `CGEventPost(kCGHIDEventTap, ...)`). Requires
macOS Accessibility permission on the daemon.
"""

from __future__ import annotations

from ..util import logger
from . import events, keymap
from .displays import DisplayInfo, resolve_display

# macOS keycodes used for synthetic zoom & paste
_MAC_KEY_V = 0x09
_MAC_KEY_EQUAL = 0x18  # + / =
_MAC_KEY_MINUS = 0x1B  # - / _

# Quartz modifier flag bits mirrored here so pure helpers stay importable anywhere.
_FLAG_SHIFT = 1 << 17
_FLAG_CONTROL = 1 << 18
_FLAG_ALTERNATE = 1 << 19
_FLAG_COMMAND = 1 << 20

_KEYCODE_TO_FLAG: dict[int, int] = {
    keymap.MAC_SHIFT: _FLAG_SHIFT,
    keymap.MAC_RIGHT_SHIFT: _FLAG_SHIFT,
    keymap.MAC_CONTROL: _FLAG_CONTROL,
    keymap.MAC_RIGHT_CONTROL: _FLAG_CONTROL,
    keymap.MAC_OPTION: _FLAG_ALTERNATE,
    keymap.MAC_RIGHT_OPTION: _FLAG_ALTERNATE,
    keymap.MAC_COMMAND: _FLAG_COMMAND,
    keymap.MAC_RIGHT_COMMAND: _FLAG_COMMAND,
}


def clamp_to_display(
    x: int, y: int, origin_x: int, origin_y: int, width: int, height: int
) -> tuple[float, float]:
    """Map local pixel coordinates (0..w-1, 0..h-1) into global Quartz display space."""
    w = max(1, int(width))
    h = max(1, int(height))
    cx = min(max(int(x), 0), w - 1)
    cy = min(max(int(y), 0), h - 1)
    return float(origin_x + cx), float(origin_y + cy)


def modifier_flags_for(held_keys: set[int]) -> int:
    """Compute the CGEventFlags bitmask for the currently held modifier keycodes."""
    mask = 0
    for kc in held_keys:
        mask |= _KEYCODE_TO_FLAG.get(kc, 0)
    return mask


class MacInjector:
    """Replays forwarded `INPUT` messages on macOS via Quartz CoreGraphics."""

    def __init__(self, display_id: str = "", _quartz=None) -> None:
        if _quartz is None:
            try:
                import Quartz  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "MacInjector requires pyobjc-framework-Quartz on macOS"
                ) from exc
            self._q = Quartz
        else:
            self._q = _quartz
        self._log = logger()
        self._display_id = display_id
        self._held_keys: set[int] = set()
        self._held_buttons: set[int] = set()
        self._pos: tuple[float, float] = (0.0, 0.0)
        self._origin: tuple[int, int] = (0, 0)
        self._size: tuple[int, int] = (1440, 900)
        self.refresh_display()

    def set_display(self, display_id: str) -> tuple[int, int]:
        self._display_id = display_id or ""
        return self.refresh_display()

    def refresh_display(self) -> tuple[int, int]:
        disp: DisplayInfo | None = resolve_display(self._display_id)
        if disp is not None:
            self._origin = (disp.x, disp.y)
            self._size = (disp.width, disp.height)
            return self._size
        try:
            bounds = self._q.CGDisplayBounds(self._q.CGMainDisplayID())
            self._origin = (int(bounds.origin.x), int(bounds.origin.y))
            self._size = (max(1, int(bounds.size.width)), max(1, int(bounds.size.height)))
        except Exception:
            pass
        return self._size

    def screen_size(self) -> tuple[int, int]:
        return self.refresh_display()

    def _post(self, ev) -> None:
        if ev is not None:
            self._q.CGEventPost(self._q.kCGHIDEventTap, ev)

    def _mouse_event_type(self, which: int, down: bool) -> tuple[int, int]:
        q = self._q
        if which == events.BUTTON_RIGHT:
            return (
                q.kCGEventRightMouseDown if down else q.kCGEventRightMouseUp,
                q.kCGMouseButtonRight,
            )
        if which == events.BUTTON_MIDDLE:
            return (
                q.kCGEventOtherMouseDown if down else q.kCGEventOtherMouseUp,
                q.kCGMouseButtonCenter,
            )
        return (
            q.kCGEventLeftMouseDown if down else q.kCGEventLeftMouseUp,
            q.kCGMouseButtonLeft,
        )

    def _move_event_type(self) -> tuple[int, int]:
        q = self._q
        if events.BUTTON_LEFT in self._held_buttons:
            return q.kCGEventLeftMouseDragged, q.kCGMouseButtonLeft
        if events.BUTTON_RIGHT in self._held_buttons:
            return q.kCGEventRightMouseDragged, q.kCGMouseButtonRight
        if events.BUTTON_MIDDLE in self._held_buttons:
            return q.kCGEventOtherMouseDragged, q.kCGMouseButtonCenter
        return q.kCGEventMouseMoved, q.kCGMouseButtonLeft

    def move(self, x: int, y: int) -> None:
        gx, gy = clamp_to_display(
            x, y, self._origin[0], self._origin[1], self._size[0], self._size[1]
        )
        self._pos = (gx, gy)
        ev_type, btn = self._move_event_type()
        ev = self._q.CGEventCreateMouseEvent(None, ev_type, (gx, gy), btn)
        self._post(ev)

    def button(self, which: int, down: bool) -> None:
        if down:
            self._held_buttons.add(which)
        else:
            self._held_buttons.discard(which)
        ev_type, btn = self._mouse_event_type(which, down)
        ev = self._q.CGEventCreateMouseEvent(None, ev_type, self._pos, btn)
        self._post(ev)

    def wheel(self, dx: int, dy: int) -> None:
        if not dx and not dy:
            return
        # Quartz kCGScrollEventUnitLine: positive dy scrolls up, positive dx scrolls left.
        ev = self._q.CGEventCreateScrollWheelEvent(
            None, self._q.kCGScrollEventUnitLine, 2, int(dy), int(dx)
        )
        self._post(ev)

    def key(self, mac_keycode: int, down: bool) -> None:
        kc = int(mac_keycode)
        if down:
            self._held_keys.add(kc)
        else:
            self._held_keys.discard(kc)
        ev = self._q.CGEventCreateKeyboardEvent(None, kc, bool(down))
        if ev is not None:
            flags = modifier_flags_for(self._held_keys)
            self._q.CGEventSetFlags(ev, flags)
            self._post(ev)

    def zoom(self, notches: int) -> None:
        steps = int(notches)
        if steps == 0:
            return
        kc = _MAC_KEY_EQUAL if steps > 0 else _MAC_KEY_MINUS
        for _ in range(min(abs(steps), 10)):
            ev_down = self._q.CGEventCreateKeyboardEvent(None, kc, True)
            ev_up = self._q.CGEventCreateKeyboardEvent(None, kc, False)
            if ev_down is not None:
                self._q.CGEventSetFlags(ev_down, _FLAG_COMMAND)
                self._post(ev_down)
            if ev_up is not None:
                self._q.CGEventSetFlags(ev_up, _FLAG_COMMAND)
                self._post(ev_up)

    def paste(self) -> None:
        self.release_all()
        ev_down = self._q.CGEventCreateKeyboardEvent(None, _MAC_KEY_V, True)
        ev_up = self._q.CGEventCreateKeyboardEvent(None, _MAC_KEY_V, False)
        if ev_down is not None:
            self._q.CGEventSetFlags(ev_down, _FLAG_COMMAND)
            self._post(ev_down)
        if ev_up is not None:
            self._q.CGEventSetFlags(ev_up, _FLAG_COMMAND)
            self._post(ev_up)

    def release_all(self) -> None:
        for kc in list(self._held_keys):
            try:
                self.key(kc, False)
            except Exception:
                self._held_keys.discard(kc)
        for btn in list(self._held_buttons):
            try:
                self.button(btn, False)
            except Exception:
                self._held_buttons.discard(btn)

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
