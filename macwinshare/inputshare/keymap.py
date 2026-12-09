"""Translate macOS virtual keycodes into Windows virtual-key codes.

macOS identifies keys by position using the Carbon `kVK_*` constants, which are
historical and in no useful order (the letter A is 0, S is 1, D is 2). Windows
uses its own `VK_*` numbering. Neither side agrees with the other, so forwarding
a keystroke means mapping between the two tables by physical key.

Two decisions worth knowing about:

**Command becomes Control.** A Mac user presses Cmd+C to copy, and Windows
expects Ctrl+C, so Cmd is mapped onto Control rather than onto the Windows key.
Without this, every shortcut you know would be wrong.

**Command and Control map to different sides.** Cmd becomes *left* Control and
the Mac's own Control key becomes *right* Control. Both behave as Ctrl on
Windows, which is what you want, but they stay distinct keys - so releasing one
cannot cancel the other and leave a modifier stuck down.

The Windows key is still reachable: it is mapped from the Mac's Option key,
since Option has no natural Windows equivalent and Alt is more usefully bound to
the physical Alt position.
"""

from __future__ import annotations

# --- Windows virtual-key codes we refer to ---------------------------------

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_CAPITAL = 0x14
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21  # Page Up
VK_NEXT = 0x22  # Page Down
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_INSERT = 0x2D
VK_DELETE = 0x2E
VK_HELP = 0x2F
VK_LWIN = 0x5B
VK_NUMPAD0 = 0x60
VK_MULTIPLY = 0x6A
VK_ADD = 0x6B
VK_SUBTRACT = 0x6D
VK_DECIMAL = 0x6E
VK_DIVIDE = 0x6F
VK_F1 = 0x70
VK_NUMLOCK = 0x90
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_OEM_1 = 0xBA  # ; :
VK_OEM_PLUS = 0xBB  # = +
VK_OEM_COMMA = 0xBC
VK_OEM_MINUS = 0xBD
VK_OEM_PERIOD = 0xBE
VK_OEM_2 = 0xBF  # / ?
VK_OEM_3 = 0xC0  # ` ~
VK_OEM_4 = 0xDB  # [ {
VK_OEM_5 = 0xDC  # \ |
VK_OEM_6 = 0xDD  # ] }
VK_OEM_7 = 0xDE  # ' "

# --- macOS virtual keycodes (Carbon kVK_*) ---------------------------------

MAC_RIGHT_COMMAND = 0x36
MAC_COMMAND = 0x37
MAC_SHIFT = 0x38
MAC_CAPSLOCK = 0x39
MAC_OPTION = 0x3A
MAC_CONTROL = 0x3B
MAC_RIGHT_SHIFT = 0x3C
MAC_RIGHT_OPTION = 0x3D
MAC_RIGHT_CONTROL = 0x3E
MAC_FUNCTION = 0x3F

#: macOS keycode -> Windows virtual-key code, by physical key position.
MAC_TO_WINDOWS: dict[int, int] = {
    # letters
    0x00: 0x41,  # A
    0x0B: 0x42,  # B
    0x08: 0x43,  # C
    0x02: 0x44,  # D
    0x0E: 0x45,  # E
    0x03: 0x46,  # F
    0x05: 0x47,  # G
    0x04: 0x48,  # H
    0x22: 0x49,  # I
    0x26: 0x4A,  # J
    0x28: 0x4B,  # K
    0x25: 0x4C,  # L
    0x2E: 0x4D,  # M
    0x2D: 0x4E,  # N
    0x1F: 0x4F,  # O
    0x23: 0x50,  # P
    0x0C: 0x51,  # Q
    0x0F: 0x52,  # R
    0x01: 0x53,  # S
    0x11: 0x54,  # T
    0x20: 0x55,  # U
    0x09: 0x56,  # V
    0x0D: 0x57,  # W
    0x07: 0x58,  # X
    0x10: 0x59,  # Y
    0x06: 0x5A,  # Z
    # digits along the top row
    0x1D: 0x30,  # 0
    0x12: 0x31,  # 1
    0x13: 0x32,  # 2
    0x14: 0x33,  # 3
    0x15: 0x34,  # 4
    0x17: 0x35,  # 5
    0x16: 0x36,  # 6
    0x1A: 0x37,  # 7
    0x1C: 0x38,  # 8
    0x19: 0x39,  # 9
    # punctuation
    0x18: VK_OEM_PLUS,  # =
    0x1B: VK_OEM_MINUS,  # -
    0x21: VK_OEM_4,  # [
    0x1E: VK_OEM_6,  # ]
    0x2A: VK_OEM_5,  # \
    0x29: VK_OEM_1,  # ;
    0x27: VK_OEM_7,  # '
    0x2B: VK_OEM_COMMA,
    0x2F: VK_OEM_PERIOD,
    0x2C: VK_OEM_2,  # /
    0x32: VK_OEM_3,  # `
    0x0A: VK_OEM_5,  # ISO section key sits where \ does on ANSI
    # editing and whitespace
    0x24: VK_RETURN,
    0x30: VK_TAB,
    0x31: VK_SPACE,
    0x33: VK_BACK,  # Mac Delete is Windows Backspace
    0x35: VK_ESCAPE,
    0x75: VK_DELETE,  # Mac Forward Delete is Windows Delete
    0x72: VK_INSERT,  # Help occupies the Insert position
    # navigation
    0x73: VK_HOME,
    0x77: VK_END,
    0x74: VK_PRIOR,
    0x79: VK_NEXT,
    0x7B: VK_LEFT,
    0x7C: VK_RIGHT,
    0x7D: VK_DOWN,
    0x7E: VK_UP,
    # modifiers - see the module docstring for why Cmd becomes Control
    MAC_COMMAND: VK_LCONTROL,
    MAC_RIGHT_COMMAND: VK_LCONTROL,
    MAC_CONTROL: VK_RCONTROL,
    MAC_RIGHT_CONTROL: VK_RCONTROL,
    MAC_SHIFT: VK_LSHIFT,
    MAC_RIGHT_SHIFT: VK_RSHIFT,
    MAC_OPTION: VK_LMENU,
    MAC_RIGHT_OPTION: VK_RMENU,
    MAC_CAPSLOCK: VK_CAPITAL,
    # function row
    0x7A: VK_F1,
    0x78: VK_F1 + 1,
    0x63: VK_F1 + 2,
    0x76: VK_F1 + 3,
    0x60: VK_F1 + 4,
    0x61: VK_F1 + 5,
    0x62: VK_F1 + 6,
    0x64: VK_F1 + 7,
    0x65: VK_F1 + 8,
    0x6D: VK_F1 + 9,
    0x67: VK_F1 + 10,
    0x6F: VK_F1 + 11,
    0x69: VK_F1 + 12,  # F13
    0x6B: VK_F1 + 13,  # F14
    0x71: VK_F1 + 14,  # F15
    0x6A: VK_F1 + 15,  # F16
    0x40: VK_F1 + 16,  # F17
    0x4F: VK_F1 + 17,  # F18
    0x50: VK_F1 + 18,  # F19
    0x5A: VK_F1 + 19,  # F20
    # keypad
    0x52: VK_NUMPAD0,
    0x53: VK_NUMPAD0 + 1,
    0x54: VK_NUMPAD0 + 2,
    0x55: VK_NUMPAD0 + 3,
    0x56: VK_NUMPAD0 + 4,
    0x57: VK_NUMPAD0 + 5,
    0x58: VK_NUMPAD0 + 6,
    0x59: VK_NUMPAD0 + 7,
    0x5B: VK_NUMPAD0 + 8,
    0x5C: VK_NUMPAD0 + 9,
    0x41: VK_DECIMAL,
    0x43: VK_MULTIPLY,
    0x45: VK_ADD,
    0x4E: VK_SUBTRACT,
    0x4B: VK_DIVIDE,
    0x4C: VK_RETURN,  # keypad Enter
    0x51: VK_OEM_PLUS,  # keypad =
    0x47: VK_NUMLOCK,  # Clear sits where Num Lock does
    # media
    0x48: VK_VOLUME_UP,
    0x49: VK_VOLUME_DOWN,
    0x4A: VK_VOLUME_MUTE,
}

#: Keys Windows expects to arrive flagged as "extended". Without the flag,
#: Windows cannot tell the arrow cluster from the keypad and some apps get the
#: numeric-keypad meaning instead of the navigation one.
EXTENDED_VKS: frozenset[int] = frozenset(
    {
        VK_LEFT,
        VK_RIGHT,
        VK_UP,
        VK_DOWN,
        VK_HOME,
        VK_END,
        VK_PRIOR,
        VK_NEXT,
        VK_INSERT,
        VK_DELETE,
        VK_DIVIDE,
        VK_NUMLOCK,
        VK_RCONTROL,
        VK_RMENU,
        VK_LWIN,
    }
)

#: macOS reports modifier changes as a bitmask rather than as key events, so we
#: diff the mask and work out which physical key moved. Values are the
#: NSEventModifierFlag masks Quartz gives us.
MODIFIER_MASKS: dict[int, int] = {
    MAC_CAPSLOCK: 1 << 16,
    MAC_SHIFT: 1 << 17,
    MAC_CONTROL: 1 << 18,
    MAC_OPTION: 1 << 19,
    MAC_COMMAND: 1 << 20,
    MAC_FUNCTION: 1 << 23,
}

#: Distinguishes left from right for the modifiers that have two keys. macOS
#: sets a device-dependent bit alongside the general mask.
MODIFIER_SIDE_MASKS: dict[int, int] = {
    MAC_SHIFT: 0x0002,
    MAC_RIGHT_SHIFT: 0x0004,
    MAC_CONTROL: 0x0001,
    MAC_RIGHT_CONTROL: 0x2000,
    MAC_OPTION: 0x0020,
    MAC_RIGHT_OPTION: 0x0040,
    MAC_COMMAND: 0x0008,
    MAC_RIGHT_COMMAND: 0x0010,
}

#: The Windows side of the modifiers, so a shortcut translator can tell a
#: modifier press from a key that might need translating.
MODIFIER_VKS: frozenset[int] = frozenset(
    {
        VK_LCONTROL,
        VK_RCONTROL,
        VK_LMENU,
        VK_RMENU,
        VK_LSHIFT,
        VK_RSHIFT,
        VK_CAPITAL,
        VK_LWIN,
    }
)

MODIFIER_KEYCODES: frozenset[int] = frozenset(
    {
        MAC_COMMAND,
        MAC_RIGHT_COMMAND,
        MAC_CONTROL,
        MAC_RIGHT_CONTROL,
        MAC_SHIFT,
        MAC_RIGHT_SHIFT,
        MAC_OPTION,
        MAC_RIGHT_OPTION,
        MAC_CAPSLOCK,
        MAC_FUNCTION,
    }
)


def to_windows_vk(mac_keycode: int) -> int | None:
    """Windows virtual-key for a macOS keycode, or None if we have no mapping."""
    return MAC_TO_WINDOWS.get(mac_keycode)


def is_extended(vk: int) -> bool:
    return vk in EXTENDED_VKS


# --- Reverse mapping: Windows virtual-key -> canonical macOS keycode -------
#
# Used when a Windows PC acts as the Primary controller, so every peer
# (macOS, Windows, Linux, Android) continues speaking one canonical wire format.

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_RWIN = 0x5C

_REVERSE_SKIP: frozenset[int] = frozenset(
    {
        # Prefer the primary key when two Mac keys map to one Windows VK.
        MAC_RIGHT_COMMAND,
    }
)

WINDOWS_TO_MAC: dict[int, int] = {}
for _mac_kc, _win_vk in MAC_TO_WINDOWS.items():
    if _mac_kc in _REVERSE_SKIP:
        continue
    WINDOWS_TO_MAC.setdefault(_win_vk, _mac_kc)

# Explicit modifier mappings when Windows drives another device:
# Windows Ctrl -> canonical MAC_COMMAND (which WindowsInjector maps back to Ctrl
# and MacInjector maps to Cmd so Ctrl+C on Windows copies cleanly on Mac too!),
# Windows Win key -> MAC_OPTION / Cmd, generic VK_SHIFT/CONTROL/MENU fallbacks.
WINDOWS_TO_MAC.update(
    {
        VK_SHIFT: MAC_SHIFT,
        VK_LSHIFT: MAC_SHIFT,
        VK_RSHIFT: MAC_RIGHT_SHIFT,
        VK_CONTROL: MAC_COMMAND,
        VK_LCONTROL: MAC_COMMAND,
        VK_RCONTROL: MAC_RIGHT_CONTROL,
        VK_MENU: MAC_OPTION,
        VK_LMENU: MAC_OPTION,
        VK_RMENU: MAC_RIGHT_OPTION,
        VK_LWIN: MAC_CONTROL,
        VK_RWIN: MAC_RIGHT_COMMAND,
        VK_CAPITAL: MAC_CAPSLOCK,
    }
)


def to_mac_keycode(windows_vk: int) -> int | None:
    """Canonical macOS keycode for a Windows virtual-key, or None if unmapped."""
    return WINDOWS_TO_MAC.get(int(windows_vk))
