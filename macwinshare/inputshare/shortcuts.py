"""Translate Mac keyboard shortcuts into their Windows equivalents.

Mapping Command onto Control gets the clipboard family right for free - Cmd+C
becomes Ctrl+C because only the modifier differs. The shortcuts that break are
the ones where Windows uses a *different key*, and no amount of modifier
remapping fixes those:

    Cmd+Left        line start       Windows uses Home, not Ctrl+Left
    Option+Left     previous word    Windows uses Ctrl+Left; Alt+Left is Back
    Cmd+Tab         switch app       Windows uses Alt+Tab
    Cmd+Q           quit             Windows uses Alt+F4

Option+Left is the one that really bites: untranslated it arrives as Alt+Left,
which in any browser navigates back a page, so trying to move the caret one word
loses whatever you were reading.

This module is pure lookup and holds no Windows types, so it can be tested
anywhere. The juggling of held modifier keys lives in the injector.

Shift is deliberately not part of any key here. Every shortcut below behaves
correctly with Shift simply passed through - Cmd+Shift+Left selects to the line
start, Cmd+Shift+Tab switches apps backwards - so treating it as a pass-through
halves the table and removes a whole class of missing-combination bugs.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .keymap import (
    VK_BACK,
    VK_END,
    VK_F1,
    VK_HOME,
    VK_LCONTROL,
    VK_LEFT,
    VK_LMENU,
    VK_LWIN,
    VK_RIGHT,
    VK_TAB,
)

VK_F4 = VK_F1 + 3
VK_V = 0x56

# Logical Mac modifiers, named so the table reads like the keyboard.
CMD = "cmd"
OPT = "opt"
CTRL = "ctrl"  # the Mac's own Control key
SHIFT = "shift"

# macOS keycodes for the keys that need translating.
_LEFT = 0x7B
_RIGHT = 0x7C
_DOWN = 0x7D
_UP = 0x7E
_TAB = 0x30
_BACKSPACE = 0x33
_Q = 0x0C
_V = 0x09


@dataclass(frozen=True)
class Chord:
    """What to send instead of the key that was pressed.

    `drop` names the Mac modifiers whose Windows keys must be let go of first,
    because the shortcut does not want them. `add` lists Windows modifier keys to
    hold for the duration instead.
    """

    vk: int
    drop: frozenset[str] = field(default_factory=frozenset)
    add: tuple[int, ...] = ()
    #: Only for explaining the mapping in logs and docs.
    label: str = ""


#: (modifiers held, macOS keycode) -> what Windows should receive.
#:
#: Modifier sets exclude Shift; see the module docstring.
SHORTCUTS: dict[tuple[frozenset[str], int], Chord] = {
    # Caret movement. Cmd+Up and Cmd+Down already arrive holding Ctrl - because
    # Cmd *is* Ctrl - so those only need the key swapped, nothing dropped.
    (frozenset({CMD}), _LEFT): Chord(VK_HOME, drop=frozenset({CMD}), label="Home"),
    (frozenset({CMD}), _RIGHT): Chord(VK_END, drop=frozenset({CMD}), label="End"),
    (frozenset({CMD}), _UP): Chord(VK_HOME, label="Ctrl+Home"),
    (frozenset({CMD}), _DOWN): Chord(VK_END, label="Ctrl+End"),
    # Word-wise movement and deletion.
    (frozenset({OPT}), _LEFT): Chord(
        VK_LEFT, drop=frozenset({OPT}), add=(VK_LCONTROL,), label="Ctrl+Left"
    ),
    (frozenset({OPT}), _RIGHT): Chord(
        VK_RIGHT, drop=frozenset({OPT}), add=(VK_LCONTROL,), label="Ctrl+Right"
    ),
    (frozenset({OPT}), _BACKSPACE): Chord(
        VK_BACK, drop=frozenset({OPT}), add=(VK_LCONTROL,), label="Ctrl+Backspace"
    ),
    # Application level.
    (frozenset({CMD}), _TAB): Chord(
        VK_TAB, drop=frozenset({CMD}), add=(VK_LMENU,), label="Alt+Tab"
    ),
    (frozenset({CMD}), _Q): Chord(
        VK_F4, drop=frozenset({CMD}), add=(VK_LMENU,), label="Alt+F4"
    ),
    # Clipboard history: Cmd+V already maps to Ctrl+V (paste), so Mac Control+V
    # opens Windows Clipboard History (Win+V) instead of also pasting.
    (frozenset({CTRL}), _V): Chord(
        VK_V, drop=frozenset({CTRL}), add=(VK_LWIN,), label="Win+V"
    ),
}


def resolve(modifiers: frozenset[str], mac_keycode: int) -> Chord | None:
    """The Windows chord for this Mac combination, or None to send it unchanged.

    Shift is ignored when matching, so it passes through to whatever the chord
    turns into.
    """
    key = (frozenset(modifiers) - {SHIFT}, int(mac_keycode))
    return SHORTCUTS.get(key)


def describe() -> list[tuple[str, str]]:
    """Human-readable pairs, for documentation and `mws` output."""
    names = {
        _LEFT: "Left", _RIGHT: "Right", _UP: "Up", _DOWN: "Down",
        _TAB: "Tab", _BACKSPACE: "Delete", _Q: "Q", _V: "V",
    }
    pretty = {CMD: "Cmd", OPT: "Option", CTRL: "Control"}
    out = []
    for (mods, keycode), chord in SHORTCUTS.items():
        left = "+".join(sorted(pretty.get(m, m) for m in mods) + [names[keycode]])
        out.append((left, chord.label))
    return sorted(out)
