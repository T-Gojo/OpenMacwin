"""The input events the controller sends and the controlled machine replays.

Each event is one `INPUT` protocol message carrying a small JSON header and no
body. Mouse movement arrives in bursts of a few hundred per second, so the
header is kept deliberately short - single-letter keys - and the frame overhead
(nonce, tag, framing) dominates at roughly a hundred bytes per event. On a LAN
that is a few tens of KB/s, which is not worth compressing away at the cost of
making the wire format hard to read while debugging.

Mouse position is sent as an **absolute coordinate in the controlled machine's
pixel space**, not as a delta. Deltas seem the obvious choice since that is what
the Mac's HID layer reports, but the two machines apply their own pointer
acceleration curves, so relative motion drifts: the remote cursor slowly
diverges from where the controller thinks it is. Tracking the position on the
controller and sending absolutes keeps the two in agreement.
"""

from __future__ import annotations

from typing import Any

from ..protocol import INPUT, Message

# Event kinds
ENTER = "enter"
LEAVE = "leave"
MOVE = "move"
BUTTON = "btn"
WHEEL = "wheel"
ZOOM = "zoom"
KEY = "key"
PASTE = "paste"

# Mouse buttons
BUTTON_LEFT = 1
BUTTON_RIGHT = 2
BUTTON_MIDDLE = 3


def _msg(ev: str, **fields: Any) -> Message:
    header: dict[str, Any] = {"ev": ev}
    header.update(fields)
    return Message(INPUT, header)


def enter(x: int, y: int, normalise_keys: bool = True) -> Message:
    """Control has crossed onto the remote screen, at that remote position.

    `normalise_keys` rides along on every crossing rather than being configured
    separately on the controlled machine, so the setting has exactly one home -
    the machine you are sitting at. An older peer ignores the field and simply
    does no translation.
    """
    return _msg(ENTER, x=int(x), y=int(y), nk=bool(normalise_keys))


def leave() -> Message:
    """Control has returned to the controller. The remote must release keys."""
    return _msg(LEAVE)


def move(x: int, y: int) -> Message:
    return _msg(MOVE, x=int(x), y=int(y))


def button(which: int, down: bool) -> Message:
    return _msg(BUTTON, b=int(which), d=bool(down))


def wheel(dx: int, dy: int) -> Message:
    return _msg(WHEEL, dx=int(dx), dy=int(dy))


def zoom(notches: int) -> Message:
    """A pinch, in whole zoom steps. Positive zooms in.

    Sent as an intent rather than as Ctrl+wheel, because how a platform zooms is
    the receiver's business - Windows uses Ctrl and the wheel, another might not.
    """
    return _msg(ZOOM, n=int(notches))


def key(mac_keycode: int, down: bool) -> Message:
    """A key event, identified by its macOS keycode.

    The controlled machine does the translation, so the controller never needs to
    know anything about the other platform's key numbering.
    """
    return _msg(KEY, k=int(mac_keycode), d=bool(down))


def paste() -> Message:
    """Paste the current clipboard on the controlled machine (Ctrl+V).

    Used after delivering a voice-dictated transcript so the controlled machine
    inserts the clipboard text cleanly regardless of held modifiers.
    """
    return _msg(PASTE)
