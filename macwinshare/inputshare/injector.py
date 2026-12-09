"""The Windows side: replay mouse and keyboard events from the controller.

Everything goes through `SendInput`, which is the only injection API that modern
Windows applications reliably believe. The older `mouse_event` and `keybd_event`
calls still exist but are documented as superseded and behave inconsistently.

Worth knowing what cannot work here, because it is a property of Windows and not
something this code can fix:

  * **UAC prompts, the lock screen and the Ctrl+Alt+Del screen.** These run on a
    separate, more privileged desktop. Injected input is discarded, by design -
    it is what stops malware from clicking "Allow" on its own elevation prompt.
  * **Windows running as administrator**, if this daemon is not. User Interface
    Privilege Isolation blocks input from a lower-integrity process, so Task
    Manager and similar will ignore the forwarded keyboard until the daemon
    itself runs elevated.

The maths in the module-level helpers is kept free of Windows types so it can be
tested on any platform; only the structures and the API call need Windows.
"""

from __future__ import annotations

import ctypes

from ..util import logger
from . import keymap, shortcuts
from .keymap import is_extended, to_windows_vk

try:
    from ctypes import wintypes

    _HAVE_WINTYPES = True
except (ImportError, ValueError):  # pragma: no cover - very old Pythons only
    _HAVE_WINTYPES = False

#: Whether input can actually be injected here.
#:
#: Note this is *not* an import check on ctypes.wintypes: that module is only a
#: set of type aliases and imports perfectly happily on macOS and Linux, so
#: testing it would report Windows everywhere. `WinDLL` is the real dividing
#: line, since it is the loader for Windows DLLs and exists nowhere else.
_HAVE_SENDINPUT = hasattr(ctypes, "WinDLL")

# --- constants -------------------------------------------------------------

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

WHEEL_DELTA = 120

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

#: SendInput's absolute coordinates are a 0..65535 fraction of the desktop,
#: not pixels.
ABSOLUTE_RANGE = 65535

BUTTON_FLAGS = {
    1: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    2: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    3: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


# --- pure helpers, testable anywhere ---------------------------------------


def normalise(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Pixel position to SendInput's 0..65535 absolute scale, clamped."""
    w = max(int(width) - 1, 1)
    h = max(int(height) - 1, 1)
    nx = int(round(min(max(int(x), 0), w) * ABSOLUTE_RANGE / w))
    ny = int(round(min(max(int(y), 0), h) * ABSOLUTE_RANGE / h))
    return nx, ny


def key_flags(vk: int, down: bool) -> int:
    flags = 0 if down else KEYEVENTF_KEYUP
    if is_extended(vk):
        flags |= KEYEVENTF_EXTENDEDKEY
    return flags


def wheel_amount(delta: int) -> int:
    """macOS reports scroll in lines; Windows counts in notches of 120."""
    return int(delta) * WHEEL_DELTA


# --- Windows structures ----------------------------------------------------

if _HAVE_WINTYPES:
    ULONG_PTR = (
        ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
    )

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class WindowsInjector:
    """Applies incoming input events to this Windows machine."""

    def __init__(self) -> None:
        if not _HAVE_SENDINPUT:
            raise RuntimeError(
                "SendInput is a Windows API; this machine cannot be controlled"
            )
        self.log = logger()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = (
            wintypes.UINT,
            ctypes.POINTER(INPUT),
            ctypes.c_int,
        )
        self._user32.SendInput.restype = wintypes.UINT
        # Per-monitor DPI awareness, or Windows lies about the desktop size and
        # the pointer lands short of the edges on a scaled display.
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except Exception:
            try:
                self._user32.SetProcessDPIAware()
            except Exception:
                pass
        #: Keys we have pressed and not yet released, so control returning to the
        #: Mac cannot leave Ctrl stuck down over here.
        self._held: set[int] = set()
        #: Whether to translate Mac shortcuts. The controller tells us on every
        #: crossing, so the setting lives in one place - on the Mac.
        self.normalise = True

    # -- geometry ----------------------------------------------------------

    def screen_size(self) -> tuple[int, int]:
        """Size of the whole virtual desktop, spanning every monitor."""
        w = self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        h = self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        return int(w) or 1920, int(h) or 1080

    # -- dispatch ----------------------------------------------------------

    def handle(self, header: dict) -> None:
        """Apply one input event. `header` is the INPUT message's JSON header."""
        from . import events

        ev = header.get("ev")
        if ev == events.MOVE:
            self.move_to(header.get("x", 0), header.get("y", 0))
        elif ev == events.ENTER:
            # Absent on older controllers, which never asked for translation.
            self.normalise = bool(header.get("nk", False))
            self.move_to(header.get("x", 0), header.get("y", 0))
            self.log.info(
                "this machine is now being controlled remotely (Mac shortcut "
                "translation %s)",
                "on" if self.normalise else "off",
            )
        elif ev == events.LEAVE:
            self.release_all()
            self.log.info("remote control ended")
        elif ev == events.BUTTON:
            self.button(int(header.get("b", 1)), bool(header.get("d")))
        elif ev == events.WHEEL:
            self.wheel(int(header.get("dx", 0)), int(header.get("dy", 0)))
        elif ev == events.ZOOM:
            self.zoom(int(header.get("n", 0)))
        elif ev == events.KEY:
            self.key(int(header.get("k", -1)), bool(header.get("d")))
        elif ev == events.PASTE:
            self.paste()
        else:
            self.log.debug("ignoring unknown input event %r", ev)

    # -- actions -----------------------------------------------------------

    def _send(self, *inputs) -> None:
        n = len(inputs)
        array = (INPUT * n)(*inputs)
        sent = self._user32.SendInput(n, array, ctypes.sizeof(INPUT))
        if sent != n:
            err = ctypes.get_last_error()
            # Error 5 is access denied: an elevated window or the secure desktop
            # has focus. Noisy to log per event, so keep it at debug.
            self.log.debug("SendInput delivered %d of %d (error %s)", sent, n, err)

    @staticmethod
    def _as_dword(value: int) -> int:
        """Two's complement for a signed value going into an unsigned field.

        mouseData is a DWORD but the wheel delta it carries is signed, and both
        scrolling down and zooming out are negative. ctypes would wrap this
        implicitly on Windows; doing it here means the value does not depend on the
        width of c_ulong, which differs between Windows and everywhere else.
        """
        return int(value) & 0xFFFFFFFF

    def _mouse(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0):
        data = self._as_dword(data)
        return INPUT(
            type=INPUT_MOUSE,
            u=_INPUTUNION(
                mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )

    def _key(self, vk: int, flags: int):
        scan = self._user32.MapVirtualKeyW(vk, 0)
        return INPUT(
            type=INPUT_KEYBOARD,
            u=_INPUTUNION(
                ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )

    def move_to(self, x: int, y: int) -> None:
        w, h = self.screen_size()
        nx, ny = normalise(x, y, w, h)
        self._send(
            self._mouse(
                MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                dx=nx,
                dy=ny,
            )
        )

    def button(self, which: int, down: bool) -> None:
        pair = BUTTON_FLAGS.get(which)
        if pair is None:
            return
        self._send(self._mouse(pair[0] if down else pair[1]))

    def wheel(self, dx: int, dy: int) -> None:
        if dy:
            self._send(self._mouse(MOUSEEVENTF_WHEEL, data=wheel_amount(dy)))
        if dx:
            self._send(self._mouse(MOUSEEVENTF_HWHEEL, data=wheel_amount(dx)))

    def zoom(self, notches: int) -> None:
        """Apply a pinch. Windows has no pinch gesture; it zooms on Ctrl+wheel.

        Control is only pressed if it is not already down - the user may be
        holding Command, which arrives as Control, and pressing it twice then
        releasing once would leave it stuck.
        """
        if not notches:
            return
        ctrl_already_down = bool(
            self._held & {keymap.VK_LCONTROL, keymap.VK_RCONTROL}
        )
        if not ctrl_already_down:
            self._send(
                self._key(keymap.VK_LCONTROL, key_flags(keymap.VK_LCONTROL, True))
            )
        self._send(self._mouse(MOUSEEVENTF_WHEEL, data=wheel_amount(notches)))
        if not ctrl_already_down:
            self._send(
                self._key(keymap.VK_LCONTROL, key_flags(keymap.VK_LCONTROL, False))
            )

    # -- Mac shortcut translation ------------------------------------------

    def _mac_modifiers(self) -> frozenset[str]:
        """Which logical Mac modifiers are currently held.

        Readable off the keys we are holding, because Command and the Mac's own
        Control map to *different* sides of Windows Control. Had both mapped to
        the same key, telling Cmd+Left from Control+Left here would be impossible.
        """
        mods = set()
        if keymap.VK_LCONTROL in self._held:
            mods.add(shortcuts.CMD)
        if keymap.VK_RCONTROL in self._held:
            mods.add(shortcuts.CTRL)
        if keymap.VK_LMENU in self._held or keymap.VK_RMENU in self._held:
            mods.add(shortcuts.OPT)
        if keymap.VK_LSHIFT in self._held or keymap.VK_RSHIFT in self._held:
            mods.add(shortcuts.SHIFT)
        return frozenset(mods)

    _DROP_KEYS = {
        shortcuts.CMD: (keymap.VK_LCONTROL,),
        shortcuts.CTRL: (keymap.VK_RCONTROL,),
        shortcuts.OPT: (keymap.VK_LMENU, keymap.VK_RMENU),
        shortcuts.SHIFT: (keymap.VK_LSHIFT, keymap.VK_RSHIFT),
    }

    _PASTE_CHORD = shortcuts.Chord(
        vk=0x56,  # 'V'
        drop=frozenset({shortcuts.CMD, shortcuts.CTRL, shortcuts.OPT, shortcuts.SHIFT}),
        add=(keymap.VK_LCONTROL,),
        label="Ctrl+V",
    )

    def paste(self) -> None:
        """Paste the current Windows clipboard cleanly into the focused field."""
        self._apply_chord(WindowsInjector._PASTE_CHORD)

    def _apply_chord(self, chord: shortcuts.Chord) -> None:
        """Send a translated shortcut, then put the keyboard back as it was.

        Modifiers the shortcut does not want are released for the duration and
        pressed again afterwards, because the user is still physically holding
        them - letting go for good would break the next keystroke.
        """
        released: list[int] = []
        for mod in chord.drop:
            for vk in self._DROP_KEYS.get(mod, ()):
                if vk in self._held:
                    self._send(self._key(vk, key_flags(vk, False)))
                    released.append(vk)

        for vk in chord.add:
            self._send(self._key(vk, key_flags(vk, True)))

        self._send(self._key(chord.vk, key_flags(chord.vk, True)))
        self._send(self._key(chord.vk, key_flags(chord.vk, False)))

        for vk in reversed(chord.add):
            self._send(self._key(vk, key_flags(vk, False)))
        for vk in released:
            self._send(self._key(vk, key_flags(vk, True)))

    # -- keys --------------------------------------------------------------

    def key(self, mac_keycode: int, down: bool) -> None:
        vk = to_windows_vk(mac_keycode)
        if vk is None:
            self.log.debug("no Windows key matches macOS keycode %s", mac_keycode)
            return

        if self.normalise and vk not in keymap.MODIFIER_VKS:
            chord = shortcuts.resolve(self._mac_modifiers(), mac_keycode)
            if chord is not None:
                # The whole chord is sent on the press. Key repeat arrives as
                # more presses, so holding the key still repeats; the matching
                # release has nothing left to do.
                if down:
                    self._apply_chord(chord)
                return

        self._send(self._key(vk, key_flags(vk, down)))
        if down:
            self._held.add(vk)
        else:
            self._held.discard(vk)

    def release_all(self) -> None:
        """Let go of everything still held. Prevents stuck modifiers."""
        for vk in sorted(self._held):
            try:
                self._send(self._key(vk, key_flags(vk, False)))
            except Exception:
                pass
        self._held.clear()
