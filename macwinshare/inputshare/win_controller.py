"""The Windows Primary controller: capture input on Windows and drive any peer.

Lets a Windows PC act as the Primary workstation — pushing your cursor off any
chosen edge of a Windows monitor seamlessly drives a Mac, another Windows PC,
a Linux desktop, or an Android phone.

Uses Win32 low-level hooks (`WH_MOUSE_LL` and `WH_KEYBOARD_LL`) on a dedicated
message-pump thread, and reuses `EdgeState` from `controller.py` so edge
resistance, corner margins, multi-edge routing, and pointer scaling behave
identically across platforms.

Event processing (`process_mouse_move`, `process_mouse_button`,
`process_mouse_wheel`, `process_key`) is kept cleanly separate from Win32
`SetWindowsHookExW` so every transition can be unit-tested on any OS.
"""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from typing import Callable

from ..protocol import Message
from ..util import logger
from . import events, keymap
from .controller import EdgeState, ScrollAccumulator
from .displays import DisplayInfo, resolve_display

_HAVE_WIN32 = hasattr(ctypes, "WinDLL")

# Win32 hook & message constants
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLMHF_INJECTED = 0x00000001
LLKHF_INJECTED = 0x00000010
WHEEL_DELTA = 120

_MOUSE_BUTTON_MAP: dict[int, tuple[int, bool]] = {
    WM_LBUTTONDOWN: (events.BUTTON_LEFT, True),
    WM_LBUTTONUP: (events.BUTTON_LEFT, False),
    WM_RBUTTONDOWN: (events.BUTTON_RIGHT, True),
    WM_RBUTTONUP: (events.BUTTON_RIGHT, False),
    WM_MBUTTONDOWN: (events.BUTTON_MIDDLE, True),
    WM_MBUTTONUP: (events.BUTTON_MIDDLE, False),
}


class WindowsController:
    """Captures mouse & keyboard on Windows and forwards them to connected peers."""

    def __init__(
        self,
        send: Callable[[Message], None],
        edge_push: float = 14.0,
        corner_margin: float = 80.0,
        gesture_gap: float = 0.15,
        pointer_speed: float = 1.0,
        normalise_keys: bool = True,
        scroll_speed: float = 1.0,
        zoom_speed: float = 1.0,
        can_cross: Callable[[], bool] | None = None,
        on_dictation: Callable[[str, str], bool] | None = None,
        edge: str = "left",
        edges_provider: Callable[[], dict[str, tuple[int, int]]] | None = None,
        on_edge_change: Callable[[str | None], None] | None = None,
        display_id: str = "",
        _test_bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        self._send = send
        self._can_cross = can_cross or (lambda: True)
        self._edges_provider = edges_provider
        self._on_edge_change = on_edge_change
        self._normalise_keys = bool(normalise_keys)
        self._zoom_speed = zoom_speed
        self._display_id = display_id
        self._log = logger()

        if _test_bounds is not None:
            ox, oy, w, h = _test_bounds
        else:
            ox, oy, w, h = self._read_display_bounds(display_id)
        self._origin_x = ox
        self._origin_y = oy

        self.state = EdgeState(
            local_size=(w, h),
            remote_size=(1920, 1080),
            edge_push=edge_push,
            corner_margin=corner_margin,
            gesture_gap=gesture_gap,
            pointer_speed=pointer_speed,
            can_cross=self._can_cross,
            edge=edge,
            edges_provider=self._edges_provider,
        )
        self._scroll = ScrollAccumulator(speed=scroll_speed)
        self._last_local: tuple[float, float] = (ox + w / 2.0, oy + h / 2.0)
        self._anchor: tuple[int, int] = (ox + w // 2, oy + h // 2)
        self._held_vks: set[int] = set()
        self._queue: queue.Queue[Message | None] = queue.Queue(maxsize=4096)
        self._stop_ev = threading.Event()
        self._hook_thread: threading.Thread | None = None
        self._sender_thread: threading.Thread | None = None
        self._hook_tid: int = 0
        self._user32 = None

    @staticmethod
    def _read_display_bounds(display_id: str = "") -> tuple[int, int, int, int]:
        disp: DisplayInfo | None = resolve_display(display_id)
        if disp is not None:
            return disp.x, disp.y, disp.width, disp.height
        if _HAVE_WIN32:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                w = int(user32.GetSystemMetrics(0)) or 1920
                h = int(user32.GetSystemMetrics(1)) or 1080
                return 0, 0, w, h
            except Exception:
                pass
        return 0, 0, 1920, 1080

    @property
    def active(self) -> bool:
        return self.state.active

    def set_remote_size(self, width: int, height: int) -> None:
        self.state.set_remote_size(width, height)

    def set_edge(self, edge: str) -> None:
        self.state.set_edge(edge)

    def set_display(self, display_id: str) -> None:
        self._display_id = display_id or ""
        ox, oy, w, h = self._read_display_bounds(self._display_id)
        self._origin_x = ox
        self._origin_y = oy
        self.state.local_w = max(1, int(w))
        self.state.local_h = max(1, int(h))

    def set_pointer_speed(self, speed: float) -> None:
        self.state.pointer_speed = min(max(float(speed), 0.1), 10.0)

    def set_scroll_speed(self, speed: float) -> None:
        self._scroll.speed = min(max(float(speed), 0.1), 10.0)

    def set_normalise_keys(self, normalise: bool) -> None:
        self._normalise_keys = bool(normalise)

    def _enqueue(self, msg: Message) -> None:
        try:
            self._queue.put_nowait(msg)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(msg)
            except queue.Empty:
                pass

    def _release(self) -> None:
        self.state.active = False
        self.state.active_edge = None
        self._held_vks.clear()
        self._scroll.reset()
        cb = getattr(self, "_on_edge_change", None)
        if cb is not None:
            try:
                cb(None)
            except Exception:
                pass

    def _set_cursor_pos(self, gx: int, gy: int) -> None:
        if self._user32 is not None:
            try:
                self._user32.SetCursorPos(int(gx), int(gy))
            except Exception:
                pass

    # -- pure event processors (unit-testable on any platform) ---------------

    def process_mouse_move(
        self, gx: float, gy: float, dx: float | None = None, dy: float | None = None
    ) -> bool:
        """Process a global mouse coordinate; return True to swallow locally."""
        if self.state.active:
            mdx = float(gx) - float(self._anchor[0]) if dx is None else float(dx)
            mdy = float(gy) - float(self._anchor[1]) if dy is None else float(dy)
            if mdx == 0.0 and mdy == 0.0:
                return True
            dec = self.state.handle_move(
                self._anchor[0] - self._origin_x,
                self._anchor[1] - self._origin_y,
                mdx,
                mdy,
            )
            if dec.action == "move":
                self._enqueue(events.move(dec.x, dec.y))
                return True
            if dec.action == "leave":
                self._enqueue(events.leave())
                self._release()
                lx = self._origin_x + int(round(dec.local_x))
                ly = self._origin_y + int(round(dec.local_y))
                self._last_local = (float(lx), float(ly))
                self._set_cursor_pos(lx, ly)
                return True
            return True

        prev_x, prev_y = self._last_local
        mdx = float(gx) - prev_x if dx is None else float(dx)
        mdy = float(gy) - prev_y if dy is None else float(dy)
        self._last_local = (float(gx), float(gy))

        rel_x = float(gx) - self._origin_x
        rel_y = float(gy) - self._origin_y
        # Ignore movements on other monitors when a specific monitor is selected.
        if (
            rel_x < -4.0
            or rel_x > self.state.local_w + 4.0
            or rel_y < -4.0
            or rel_y > self.state.local_h + 4.0
        ):
            return False

        dec = self.state.handle_move(rel_x, rel_y, mdx, mdy)
        if dec.action == "enter":
            chosen_edge = dec.edge or self.state.edge
            cb = getattr(self, "_on_edge_change", None)
            if cb is not None:
                cb(chosen_edge)
            self._anchor = (
                self._origin_x + self.state.local_w // 2,
                self._origin_y + self.state.local_h // 2,
            )
            self._set_cursor_pos(self._anchor[0], self._anchor[1])
            self._scroll.reset()
            self._enqueue(
                events.enter(dec.x, dec.y, normalise_keys=self._normalise_keys)
            )
            return True
        return False

    def process_mouse_button(self, wm_msg: int) -> bool:
        if not self.state.active:
            return False
        mapped = _MOUSE_BUTTON_MAP.get(wm_msg)
        if mapped is None:
            return True
        which, down = mapped
        self._enqueue(events.button(which, down))
        return True

    def process_mouse_wheel(self, wm_msg: int, raw_delta: int) -> bool:
        if not self.state.active:
            return False
        notches = int(round(raw_delta / float(WHEEL_DELTA)))
        if notches == 0 and raw_delta != 0:
            notches = 1 if raw_delta > 0 else -1
        if wm_msg == WM_MOUSEWHEEL:
            self._enqueue(events.wheel(0, notches))
        elif wm_msg == WM_MOUSEHWHEEL:
            self._enqueue(events.wheel(notches, 0))
        return True

    def process_key(self, vk: int, down: bool) -> bool:
        if not self.state.active:
            return False
        vk_int = int(vk)
        if down:
            self._held_vks.add(vk_int)
        else:
            self._held_vks.discard(vk_int)

        # Emergency release: Ctrl + Alt + Esc returns control home immediately.
        if (
            down
            and vk_int == keymap.VK_ESCAPE
            and ({keymap.VK_CONTROL, keymap.VK_LCONTROL, keymap.VK_RCONTROL} & self._held_vks)
            and ({keymap.VK_MENU, keymap.VK_LMENU, keymap.VK_RMENU} & self._held_vks)
        ):
            self._enqueue(events.leave())
            self._release()
            return True

        mac_kc = keymap.to_mac_keycode(vk_int)
        if mac_kc is not None:
            self._enqueue(events.key(mac_kc, down))
        return True

    # -- runtime threads -----------------------------------------------------

    def start(self) -> None:
        if not _HAVE_WIN32:
            raise RuntimeError("WindowsController can only run on Windows")
        self._stop_ev.clear()
        self._sender_thread = threading.Thread(
            target=self._sender_loop, name="win-input-sender", daemon=True
        )
        self._sender_thread.start()
        self._hook_thread = threading.Thread(
            target=self._hook_loop, name="win-input-hooks", daemon=True
        )
        self._hook_thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self.state.active:
            try:
                self._enqueue(events.leave())
            except Exception:
                pass
            self._release()
        self._enqueue(None)  # type: ignore[arg-type]
        if self._user32 is not None and self._hook_tid:
            try:
                self._user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hook_thread is not None:
            self._hook_thread.join(timeout=2.0)
        if self._sender_thread is not None:
            self._sender_thread.join(timeout=2.0)

    def _sender_loop(self) -> None:
        while not self._stop_ev.is_set():
            msg = self._queue.get()
            if msg is None:
                break
            try:
                self._send(msg)
            except Exception as exc:
                self._log.debug("WindowsController send failed: %s", exc)
                self._release()

    def _hook_loop(self) -> None:  # pragma: no cover - Win32 hook message loop
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32 = user32
        self._hook_tid = int(kernel32.GetCurrentThreadId())

        ULONG_PTR = (
            ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
        )

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        HOOKPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )

        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.restype = ctypes.c_ssize_t

        def _mouse_proc(nCode, wParam, lParam):
            if nCode >= 0:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (info.flags & LLMHF_INJECTED):
                    wm = int(wParam)
                    swallow = False
                    if wm == WM_MOUSEMOVE:
                        swallow = self.process_mouse_move(info.pt.x, info.pt.y)
                    elif wm in _MOUSE_BUTTON_MAP:
                        swallow = self.process_mouse_button(wm)
                    elif wm in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                        raw = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                        swallow = self.process_mouse_wheel(wm, raw)
                    if swallow:
                        return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def _kbd_proc(nCode, wParam, lParam):
            if nCode >= 0:
                info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (info.flags & LLKHF_INJECTED):
                    wm = int(wParam)
                    down = wm in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    up = wm in (WM_KEYUP, WM_SYSKEYUP)
                    if (down or up) and self.process_key(info.vkCode, down):
                        return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        mouse_cb = HOOKPROC(_mouse_proc)
        kbd_cb = HOOKPROC(_kbd_proc)
        h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_cb, 0, 0)
        h_kbd = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kbd_cb, 0, 0)
        if not h_mouse or not h_kbd:
            self._log.error("SetWindowsHookExW failed on Windows")
            if h_mouse:
                user32.UnhookWindowsHookEx(h_mouse)
            if h_kbd:
                user32.UnhookWindowsHookEx(h_kbd)
            return

        try:
            msg = wintypes.MSG()
            while not self._stop_ev.is_set():
                res = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
                if res <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(h_mouse)
            user32.UnhookWindowsHookEx(h_kbd)
