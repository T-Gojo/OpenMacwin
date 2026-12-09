"""The macOS side: capture input, suppress it locally, forward it on.

Split in two on purpose. `EdgeState` is the decision-making - when does the
pointer leave, where does it land, when does it come back - and holds no
reference to Quartz, so it can be unit tested on any machine. `MacController` is
the Quartz plumbing that feeds it.

Three things here are less obvious than they look.

**The cursor is unhooked from the mouse rather than repeatedly repositioned.**
While the remote machine has control the pointer must stop moving on the Mac,
but the mouse must keep reporting movement. The tempting approach is to warp the
cursor back to a fixed point after every event; the problem is that warping
generates a mouse-moved event, which re-enters our own tap, and separating the
real movement from our own correction is fiddly and races.
`CGAssociateMouseAndMouseCursorPosition(False)` disconnects the two outright: the
pointer sits still, the deltas keep arriving, and nothing we do feeds back.

**Events are queued, not sent from the tap callback.** macOS gives an event tap a
deadline, and silently disables it if the callback overruns - which a blocking
`sendall` on a busy network will do. The callback therefore only decides and
enqueues; a sender thread does the socket work. A tap that has been disabled is
re-enabled when we are told about it.

**Position is tracked here, in the remote machine's coordinates.** See the note
in events.py about why absolute beats relative.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass

from ..util import logger
from . import events
from .keymap import (
    MAC_CAPSLOCK,
    MAC_FUNCTION,
    MODIFIER_MASKS,
    MODIFIER_SIDE_MASKS,
)

#: How far the pointer must keep pushing into the edge before control crosses.
#: Without this, brushing the edge while aiming for something in the dock or the
#: menu bar would throw you onto the other machine.
DEFAULT_EDGE_PUSH = 14.0
VALID_EDGES = ("left", "right", "top", "bottom")

#: Treat anything this close to x=0 as "against the left edge". macOS clamps the
#: pointer at 0 and keeps reporting negative deltas, so this only needs to be
#: wide enough to cover rounding.
EDGE_BAND = 1.0

#: How far the pointer must clear the edge, after control returns to the Mac,
#: before another crossing is allowed to arm.
#:
#: Without this, a single continuous swipe that pushes control back to the Mac
#: does not stop moving the instant the OS reports the crossing - the finger is
#: still travelling. The very next delta from that same swipe would otherwise
#: retrace the 3-4px landing gap and cross straight back to the remote machine,
#: so leaving and entering flap back and forth many times a second and control
#: never settles on the Mac. Requiring a deliberate clearance first forces the
#: swipe to actually end before the edge can be armed again.
REARM_CLEARANCE = 60.0

#: Height excluded at the very top and bottom of the crossing edge, in pixels.
#:
#: The top-left corner is the Apple menu and the bottom-left is usually the Dock,
#: so those are places the pointer is deliberately driven hard into the edge with
#: no intention of leaving the machine. Treating the whole edge as live means
#: reaching for either one throws control onto the other computer.
DEFAULT_CORNER_MARGIN = 80.0

#: Where the pointer lands, measured in from the edge it arrived through.
#:
#: Landing exactly on the boundary would leave it one jitter away from crossing
#: straight back, in either direction.
ENTRY_INSET = 6.0

#: Multiplier applied to pointer movement on the remote screen.
#:
#: Movement is otherwise one-to-one, which feels slow whenever the remote screen
#: is bigger than this one: covering a 1920px screen from a 1470px one takes about
#: a third more hand travel for the same visual distance. Note that the remote's
#: own pointer speed and acceleration settings cannot help, because we send
#: absolute positions and those settings only affect relative motion.
DEFAULT_POINTER_SPEED = 1.0

#: Guard rails. A typo here makes the pointer unusable on the other machine, and
#: fixing it means walking over to that keyboard.
MIN_POINTER_SPEED = 0.1
MAX_POINTER_SPEED = 10.0

#: Trackpad gesture event types.  These are AppKit ``NSEvent`` types, not
#: Quartz ``CGEvent`` types.  A Core Graphics event tap cannot receive them;
#: they are monitored separately through ``NSEvent`` below.
NS_EVENT_MAGNIFY = 30
NS_EVENT_SMART_MAGNIFY = 32
NS_EVENT_ROTATE = 18
NS_EVENT_SWIPE = 31
NS_EVENT_BEGIN_GESTURE = 19
NS_EVENT_END_GESTURE = 20
NS_EVENT_GESTURE = 29

#: How much accumulated pinch makes one zoom step on the other machine.
#:
#: Windows has no pinch gesture; it zooms with Ctrl and the scroll wheel, in whole
#: steps. A pinch arrives as a stream of small magnification deltas, so they are
#: summed and a step emitted once this much has built up. A full comfortable pinch
#: totals somewhere around 1.0, so this gives roughly four steps.
ZOOM_PER_NOTCH = 0.25

#: Steps sent for a two-finger double tap, which is one discrete "zoom to this".
SMART_ZOOM_NOTCHES = 3

#: How far a finger travels for one notch of the Windows scroll wheel.
#:
#: Windows scrolls in notches - one wheel click, three lines by default - and has
#: no concept of a partial one. A trackpad has no notches at all: it reports a
#: stream of small pixel movements, dozens per second. Treating each of those as a
#: whole notch is what made scrolling run away, so they are accumulated instead and
#: a notch is emitted once this much travel has built up.
SCROLL_PIXELS_PER_NOTCH = 48.0

#: Stillness that ends one gesture and begins the next, in seconds.
#:
#: Crossing deliberately takes two separate movements: one to bring the pointer
#: to the edge, then another that starts with it already resting there. A single
#: sweep across the screen therefore stops at the edge no matter how hard it
#: pushes, which is what stops the pointer escaping while you are working near
#: the edge or in a corner.
#:
#: Any pause counts, not just lifting a finger - macOS sends no movement events
#: while the pointer is stationary, so holding still ends the gesture too. 150ms
#: is long enough to tell a deliberate stop from the gap between two frames of a
#: continuous drag, which arrives every 8-16ms.
GESTURE_GAP = 0.15

#: Quartz field id for the Unix PID that posted a synthetic CGEvent (0 for HID).
CG_EVENT_SOURCE_UNIX_PID = 40

#: Mac virtual keycode of V, and the Command / Control bits of CGEventFlags.
MAC_V = 0x09
CG_FLAG_COMMAND = 1 << 20
CG_FLAG_CONTROL = 1 << 18

#: Timings for Fn-key voice dictation (Wispr Flow, macOS Dictation, ...) while
#: driving a remote machine:
#:   * A press shorter than DICTATION_TAP_MAX_SECONDS may be the first tap of a
#:     double-tap hands-free lock; a longer hold is push-to-talk.
#:   * A second press within DICTATION_DOUBLE_TAP_SECONDS latches hands-free
#:     mode until Fn is pressed again.
#:   * After recording stops, we watch for the transcript for up to
#:     DICTATION_AWAIT_SECONDS, then stay in cooldown briefly so the dictation
#:     helper's synthetic Cmd+V and clipboard restoration do not leak out.
DICTATION_TAP_MAX_SECONDS = 0.35
DICTATION_DOUBLE_TAP_SECONDS = 0.45
DICTATION_SHORT_TAP_AWAIT_SECONDS = 2.5
DICTATION_AWAIT_SECONDS = 10.0
DICTATION_LOCK_MAX_SECONDS = 300.0
DICTATION_COOLDOWN_SECONDS = 0.65


class DictationState:
    """Tracks Fn hold-to-talk and double-press lock while driving a peer.

    Pure state machine with no Quartz or AppKit imports, so every gesture timing
    and clipboard-restore edge case can be unit tested deterministically.
    """

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self.phase: str = "idle"
        self.utterance_id: int = 0
        self.fn_down: bool = False
        self.baseline_count: int = 0
        self.baseline_text: str = ""
        self._press_started_at: float = float("-inf")
        self._first_tap_up_at: float = float("-inf")
        self._stopping_lock: bool = False
        self._deadline: float = float("-inf")
        self._delivered_utterance: int = -1
        self._last_seen_count: int = -1

    @property
    def armed(self) -> bool:
        return self.phase != "idle"

    @property
    def should_swallow_synthetic(self) -> bool:
        self.tick()
        return self.phase != "idle"

    def needs_baseline(self) -> bool:
        """True when the next Fn press will begin a brand-new utterance."""
        self.tick()
        if self.phase in ("idle", "cooldown"):
            return True
        if self.phase == "awaiting_transcript":
            now = self._clock()
            is_double_tap = (
                (now - self._first_tap_up_at) <= DICTATION_DOUBLE_TAP_SECONDS
                and self._delivered_utterance != self.utterance_id
            )
            return not is_double_tap
        return False

    def on_fn(
        self, down: bool, baseline_count: int = 0, baseline_text: str = ""
    ) -> bool:
        self.tick()
        now = self._clock()

        if down:
            if self.fn_down:
                return self.armed
            self.fn_down = True
            self._press_started_at = now

            if self.phase == "locked_recording":
                # Single press while locked ends hands-free recording on release.
                self._stopping_lock = True
                return True

            if (
                self.phase == "awaiting_transcript"
                and (now - self._first_tap_up_at) <= DICTATION_DOUBLE_TAP_SECONDS
                and self._delivered_utterance != self.utterance_id
            ):
                # Second tap within the double-tap window: latch hands-free mode.
                self.phase = "locked_recording"
                self._stopping_lock = False
                self._first_tap_up_at = float("-inf")
                self._deadline = now + DICTATION_LOCK_MAX_SECONDS
                return True

            self.utterance_id += 1
            self.phase = "recording"
            self._stopping_lock = False
            self._first_tap_up_at = float("-inf")
            self.baseline_count = int(baseline_count)
            self.baseline_text = baseline_text or ""
            self._last_seen_count = int(baseline_count)
            self._deadline = now + DICTATION_LOCK_MAX_SECONDS
            return True

        if not self.fn_down:
            return self.armed
        self.fn_down = False

        if self.phase == "locked_recording":
            if self._stopping_lock:
                self._stopping_lock = False
                self.phase = "awaiting_transcript"
                self._deadline = now + DICTATION_AWAIT_SECONDS
            return self.armed

        if self.phase == "recording":
            held_for = now - self._press_started_at
            self.phase = "awaiting_transcript"
            if held_for < DICTATION_TAP_MAX_SECONDS:
                self._first_tap_up_at = now
                self._deadline = now + DICTATION_SHORT_TAP_AWAIT_SECONDS
            else:
                self._first_tap_up_at = float("-inf")
                self._deadline = now + DICTATION_AWAIT_SECONDS
        return self.armed

    def on_physical_key(self, _mac_keycode: int) -> None:
        """Cancel hold-to-talk when Fn is used as a modifier (e.g. Fn+Delete)."""
        if self.phase == "recording" and self.fn_down:
            self.reset()

    def on_clipboard(
        self, change_count: int, text: str | None
    ) -> tuple[str, str] | None:
        self.tick()
        if self.phase in ("idle", "cooldown"):
            return None
        if self._delivered_utterance == self.utterance_id:
            return None
        count = int(change_count)
        if count == self.baseline_count or count == self._last_seen_count:
            return None
        candidate = text or ""
        if not candidate:
            # Caught NSPasteboard mid-clearContents before setString finished.
            return None
        self._last_seen_count = count
        if candidate == self.baseline_text and self.phase in (
            "recording",
            "locked_recording",
        ):
            return None
        return self._accept(candidate)

    def on_sink_text(self, text: str | None) -> tuple[str, str] | None:
        self.tick()
        if self.phase in ("idle", "cooldown"):
            return None
        if self._delivered_utterance == self.utterance_id:
            return None
        candidate = text or ""
        if not candidate:
            return None
        return self._accept(candidate)

    def on_helper_paste(self) -> str | None:
        """A dictation helper pasted on its own; mark this utterance delivered.

        Returns the baseline clipboard text when an utterance was in flight
        (so the caller can suppress its restore), or None when idle.
        """
        self.tick()
        if self.phase == "idle":
            return None
        baseline = self.baseline_text
        self._accept("")
        return baseline

    def _accept(self, text: str) -> tuple[str, str]:
        now = self._clock()
        self._delivered_utterance = self.utterance_id
        self._stopping_lock = False
        self._first_tap_up_at = float("-inf")
        self.phase = "cooldown"
        self._deadline = now + DICTATION_COOLDOWN_SECONDS
        return (text, self.baseline_text)

    def tick(self) -> bool:
        if self.phase != "idle" and self._clock() >= self._deadline:
            self.reset()
        return self.armed

    def reset(self) -> None:
        self.phase = "idle"
        self.fn_down = False
        self._stopping_lock = False
        self._first_tap_up_at = float("-inf")
        self._deadline = float("-inf")


class MacDictationSink:
    """Invisible AppKit text sink that shields Mac windows during remote dictation.

    While the user dictates onto a remote Windows machine, making MacWinShare's
    own 4x4 near-transparent text view frontmost prevents Wispr Flow (or macOS
    Dictation) from typing or pasting the transcript into whatever Mac window
    happened to be focused before the pointer crossed over. All methods run on
    the main thread inside ``MacController.pump_events``.
    """

    def __init__(self, appkit, log) -> None:
        self._ak = appkit
        self._log = log
        self.active: bool = False
        self.utterance_id: int = -1
        self._win = None
        self._tv = None
        self._prev_app = None
        self._last_text: str = ""

    def _ensure_window(self) -> bool:
        if self._win is not None:
            return True
        AK = self._ak
        try:
            import objc

            if not hasattr(MacDictationSink, "_SinkWindowCls"):
                class _SinkWindow(AK.NSWindow):
                    def canBecomeKeyWindow(self):
                        return True

                    def canBecomeMainWindow(self):
                        return True

                class _SinkTextView(AK.NSTextView):
                    def performKeyEquivalent_(self, event):
                        flags = int(event.modifierFlags())
                        chars = str(event.charactersIgnoringModifiers() or "").lower()
                        if (flags & int(AK.NSEventModifierFlagCommand)) and chars == "v":
                            self.paste_(None)
                            return True
                        return objc.super(_SinkTextView, self).performKeyEquivalent_(
                            event
                        )

                    def keyDown_(self, event):
                        flags = int(event.modifierFlags())
                        chars = str(event.charactersIgnoringModifiers() or "").lower()
                        if (flags & int(AK.NSEventModifierFlagCommand)) and chars == "v":
                            self.paste_(None)
                            return
                        objc.super(_SinkTextView, self).keyDown_(event)

                MacDictationSink._SinkWindowCls = _SinkWindow
                MacDictationSink._SinkTextViewCls = _SinkTextView

            app = AK.NSApplication.sharedApplication()
            if app.mainMenu() is None:
                main_menu = AK.NSMenu.alloc().init()
                edit_item = AK.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    "Edit", None, ""
                )
                edit_menu = AK.NSMenu.alloc().initWithTitle_("Edit")
                paste_item = AK.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    "Paste", "paste:", "v"
                )
                edit_menu.addItem_(paste_item)
                edit_item.setSubmenu_(edit_menu)
                main_menu.addItem_(edit_item)
                app.setMainMenu_(main_menu)

            win = MacDictationSink._SinkWindowCls.alloc().initWithContentRect_styleMask_backing_defer_(
                AK.NSMakeRect(0, 0, 4, 4),
                AK.NSWindowStyleMaskTitled,
                AK.NSBackingStoreBuffered,
                False,
            )
            win.setAlphaValue_(0.02)
            win.setHasShadow_(False)
            win.setReleasedWhenClosed_(False)
            behavior = (
                int(getattr(AK, "NSWindowCollectionBehaviorCanJoinAllSpaces", 1 << 0))
                | int(getattr(AK, "NSWindowCollectionBehaviorStationary", 1 << 4))
                | int(getattr(AK, "NSWindowCollectionBehaviorIgnoresCycle", 1 << 6))
                | int(
                    getattr(
                        AK, "NSWindowCollectionBehaviorFullScreenAuxiliary", 1 << 8
                    )
                )
            )
            win.setCollectionBehavior_(behavior)

            tv = MacDictationSink._SinkTextViewCls.alloc().initWithFrame_(
                AK.NSMakeRect(0, 0, 4, 4)
            )
            tv.setEditable_(True)
            tv.setRichText_(False)
            win.setContentView_(tv)
            self._win = win
            self._tv = tv
            return True
        except Exception:
            self._log.debug("could not build dictation sink window", exc_info=True)
            return False

    def activate(self, utterance_id: int) -> None:
        if not self._ensure_window():
            return
        AK = self._ak
        try:
            if not self.active:
                front = AK.NSWorkspace.sharedWorkspace().frontmostApplication()
                if front is not None and int(front.processIdentifier()) != os.getpid():
                    self._prev_app = front
            self.utterance_id = utterance_id
            self._last_text = ""
            self._tv.setString_("")
            self._win.makeKeyAndOrderFront_(None)
            self._win.makeFirstResponder_(self._tv)
            AK.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            self.active = True
        except Exception:
            self._log.debug("could not activate dictation sink", exc_info=True)

    def poll_text(self) -> str:
        if not self.active or self._tv is None:
            return ""
        try:
            val = str(self._tv.string() or "")
        except Exception:
            return ""
        if val and val != self._last_text:
            self._last_text = val
            return val
        return ""

    def deactivate(self) -> None:
        if not self.active:
            return
        self.active = False
        self.utterance_id = -1
        self._last_text = ""
        try:
            if self._tv is not None:
                self._tv.setString_("")
            if self._win is not None:
                self._win.orderOut_(None)
            if self._prev_app is not None:
                self._prev_app.activateWithOptions_(0)
        except Exception:
            self._log.debug("could not deactivate dictation sink", exc_info=True)
        finally:
            self._prev_app = None


class ScrollAccumulator:
    """Turns macOS scrolling into whole Windows wheel notches.

    Two kinds of device arrive through the same event, and they need opposite
    treatment:

    A **wheel** reports discrete line counts. One click is one notch, and should
    stay one notch.

    A **trackpad** reports continuous pixel movement - a flick is dozens of small
    deltas. Each of those is a fraction of a notch, so they are summed and a notch
    is emitted only when enough travel has built up. The remainder is kept, so slow
    scrolling still moves rather than being rounded away to nothing.

    Both are converted to pixels first, which makes one wheel click come out as
    exactly one notch and keeps a single code path.

    No Quartz here, so it is testable anywhere.
    """

    def __init__(
        self,
        speed: float = 1.0,
        pixels_per_notch: float = SCROLL_PIXELS_PER_NOTCH,
    ) -> None:
        self.speed = max(float(speed), 0.01)
        self.pixels_per_notch = max(float(pixels_per_notch), 1.0)
        self._ax = 0.0
        self._ay = 0.0

    def feed(
        self,
        point_dx: float,
        point_dy: float,
        line_dx: float,
        line_dy: float,
        continuous: bool,
    ) -> tuple[int, int] | None:
        """Returns whole (dx, dy) notches to send, or None if not yet a notch."""
        ppn = self.pixels_per_notch

        px, py = float(point_dx), float(point_dy)
        if not continuous or (px == 0.0 and py == 0.0):
            # A wheel, or a device that only reports lines: one line is one notch.
            px, py = float(line_dx) * ppn, float(line_dy) * ppn

        self._ax += px * self.speed
        self._ay += py * self.speed

        # Truncate toward zero so direction is never flipped by rounding.
        nx = int(self._ax / ppn)
        ny = int(self._ay / ppn)
        if nx:
            self._ax -= nx * ppn
        if ny:
            self._ay -= ny * ppn
        return (nx, ny) if (nx or ny) else None

    def reset(self) -> None:
        """Drop any part-built notch, e.g. when control changes machine."""
        self._ax = 0.0
        self._ay = 0.0


class ZoomAccumulator:
    """Turns a pinch into whole Ctrl+wheel steps.

    Same shape as the scroll accumulator and for the same reason: the gesture is
    continuous and the destination is not. macOS reports a pinch as a run of small
    magnification deltas - a few hundredths each - while Windows zooms in discrete
    steps. Summing them and keeping the remainder means a slow careful pinch still
    zooms, instead of every delta being rounded away to nothing or, worse, each one
    becoming a full step.
    """

    def __init__(self, speed: float = 1.0, per_notch: float = ZOOM_PER_NOTCH) -> None:
        self.speed = max(float(speed), 0.01)
        self.per_notch = max(float(per_notch), 0.01)
        self._accum = 0.0

    def feed(self, magnification: float) -> int:
        """Whole zoom steps to send. 0 means not enough pinch yet."""
        self._accum += float(magnification) * self.speed
        notches = int(self._accum / self.per_notch)  # truncates toward zero
        if notches:
            self._accum -= notches * self.per_notch
        return notches

    def reset(self) -> None:
        self._accum = 0.0


@dataclass
class Decision:
    """What should happen as a result of one input event."""

    action: str  # "pass" | "enter" | "move" | "leave"
    x: int = 0
    y: int = 0
    #: Where to put the Mac's own pointer when control comes back.
    local_x: float = 0.0
    local_y: float = 0.0
    #: Which edge triggered enter/leave (when multi-edge routing is active).
    edge: str = ""


class EdgeState:
    """Decides when control crosses between machines, and tracks the pointer.

    Pure logic: no Quartz, no sockets. Safe to unit test anywhere.
    """

    def __init__(
        self,
        local_size: tuple[int, int],
        remote_size: tuple[int, int],
        edge_push: float = DEFAULT_EDGE_PUSH,
        corner_margin: float = DEFAULT_CORNER_MARGIN,
        gesture_gap: float = GESTURE_GAP,
        pointer_speed: float = DEFAULT_POINTER_SPEED,
        clock=time.monotonic,
        can_cross=None,
        edge: str = "left",
        edges_provider=None,
    ) -> None:
        self.local_w, self.local_h = local_size
        self.remote_w, self.remote_h = remote_size
        self.edge_push = edge_push
        self.corner_margin = corner_margin
        self.gesture_gap = gesture_gap
        self.edge = edge if edge in VALID_EDGES else "left"
        #: Optional callable returning {edge: (remote_w, remote_h)} for every
        #: armed edge simultaneously (e.g. Windows PC on left + Android phone on bottom).
        self.edges_provider = edges_provider
        #: Asked at the moment a push would cross: is there a machine on the
        #: other side that will take control? Without one the edge stays an
        #: ordinary screen edge.
        self.can_cross = can_cross
        self.pointer_speed = min(
            max(float(pointer_speed), MIN_POINTER_SPEED), MAX_POINTER_SPEED
        )
        #: Sub-pixel position on the remote screen. Movement is accumulated here
        #: as floats and only rounded on the way out, because rounding each
        #: scaled delta separately turns a 1px twitch into 2px at speed 1.5 and
        #: makes slow movement wildly over-sensitive.
        self._fx = 0.0
        self._fy = 0.0
        #: Injectable so tests can drive gestures without sleeping.
        self._clock = clock
        self.active = False
        self.active_edge: str | None = None
        self._candidate_edge: str | None = None
        self._exit_edge: str = self.edge
        self.remote_x = 0
        self.remote_y = 0
        self._push = 0.0
        #: Accumulated push against the edge control came in through, which is
        #: also the edge it leaves by.
        self._exit_push = 0.0
        #: Armed means "allowed to start accumulating a push toward crossing".
        #: Cleared on every return to the Mac; set again once the pointer has
        #: put real distance between itself and the edge.
        self._armed = True
        self._last_move_at = float("-inf")
        #: Whether the gesture in progress is allowed to push through the edge.
        #: Only true for a gesture that *began* with the pointer already there,
        #: which is what makes crossing a deliberate second movement.
        self._may_push = False
        self._may_exit = False

    def set_remote_size(self, width: int, height: int) -> None:
        self.remote_w = max(1, int(width))
        self.remote_h = max(1, int(height))

    def set_edge(self, edge: str) -> None:
        norm = (edge or "left").strip().lower()
        if norm in VALID_EDGES and norm != self.edge:
            self.edge = norm
            self._exit_edge = norm
            self._candidate_edge = None
            self._push = 0.0
            self._exit_push = 0.0
            self._may_push = False
            self._may_exit = False
            self._armed = True

    def release(self) -> None:
        """Force control back to the Mac, e.g. when the link dies."""
        self.active = False
        self.active_edge = None
        self._candidate_edge = None
        self._push = 0.0
        self._exit_push = 0.0
        self._armed = False
        self._may_push = False
        self._may_exit = False

    def in_corner(self, coord: float, span: int | None = None, edge: str | None = None) -> bool:
        """Is this coordinate inside the excluded corner band of the crossing edge?"""
        if self.corner_margin <= 0:
            return False
        e = edge or self.edge
        limit = (self.local_h if e in ("left", "right") else self.local_w) if span is None else span
        return coord < self.corner_margin or coord > (limit - 1) - self.corner_margin

    def _edge_metrics(
        self, edge: str, cursor_x: float, cursor_y: float, dx: float, dy: float
    ) -> tuple[float, float, float, int]:
        if edge == "left":
            return cursor_x, -dx, cursor_y, self.local_h
        if edge == "right":
            return max(0.0, (self.local_w - 1) - cursor_x), dx, cursor_y, self.local_h
        if edge == "top":
            return cursor_y, -dy, cursor_x, self.local_w
        return max(0.0, (self.local_h - 1) - cursor_y), dy, cursor_x, self.local_w

    # -- movement ----------------------------------------------------------

    def _begins_new_gesture(self) -> bool:
        """Has enough stillness passed to count this as a fresh movement?

        Mutates the timestamp, so it must be called exactly once per event.
        """
        now = self._clock()
        gap = now - self._last_move_at
        self._last_move_at = now
        return gap >= self.gesture_gap

    def handle_move(self, cursor_x: float, cursor_y: float, dx: float, dy: float) -> Decision:
        fresh = self._begins_new_gesture()
        if not self.active:
            return self._maybe_enter(cursor_x, cursor_y, dx, dy, fresh)
        return self._move_on_remote(dx, dy, fresh)

    def _maybe_enter(
        self, cursor_x: float, cursor_y: float, dx: float, dy: float, fresh: bool
    ) -> Decision:
        if not self._armed:
            rearm_dist, _, _, _ = self._edge_metrics(
                self._exit_edge or self.edge, cursor_x, cursor_y, dx, dy
            )
            if rearm_dist >= REARM_CLEARANCE:
                self._armed = True

        if self.edges_provider is not None:
            provided = self.edges_provider() or {}
            active_map = {
                e: sz for e, sz in provided.items() if e in VALID_EDGES and sz is not None
            }
            watch_edges = list(active_map.keys()) if active_map else [self.edge]
        else:
            active_map = {self.edge: (self.remote_w, self.remote_h)}
            watch_edges = [self.edge]

        # Find which watched edge (if any) the pointer is currently pressed against.
        hit_edge = None
        hit_metrics = None
        for e in watch_edges:
            m = self._edge_metrics(e, cursor_x, cursor_y, dx, dy)
            if m[0] <= EDGE_BAND:
                if hit_edge is None or (e == self._candidate_edge) or (m[1] > hit_metrics[1]):
                    hit_edge = e
                    hit_metrics = m

        if hit_edge is None or hit_metrics is None:
            self._may_push = False
            self._candidate_edge = None
            self._push = 0.0
            return Decision("pass")

        _dist, outward, along, span = hit_metrics

        if fresh:
            self._may_push = True
            self._candidate_edge = hit_edge
            self._push = 0.0
        elif self._candidate_edge != hit_edge:
            self._may_push = False
            self._candidate_edge = None

        if not self._may_push or not self._armed or self.in_corner(along, span, edge=hit_edge):
            self._push = 0.0
            return Decision("pass")

        if outward <= 0:
            self._push = 0.0
            return Decision("pass")

        self._push += outward
        if self._push < self.edge_push:
            return Decision("pass")

        if hit_edge not in active_map or (self.can_cross is not None and not self.can_cross()):
            self._push = 0.0
            self._may_push = False
            return Decision("blocked")

        rw, rh = active_map[hit_edge]
        self.set_remote_size(rw, rh)
        self.active = True
        self.active_edge = hit_edge
        self._exit_edge = hit_edge
        self._candidate_edge = None
        self._push = 0.0
        self._exit_push = 0.0
        self._may_push = False
        self._may_exit = False
        fraction = min(max(0.0 if span <= 1 else along / float(span), 0.0), 1.0)
        inset = int(ENTRY_INSET)
        if hit_edge == "left":
            self._fx = float(max(0, self.remote_w - 1 - inset))
            self._fy = fraction * max(0, self.remote_h - 1)
        elif hit_edge == "right":
            self._fx = float(min(max(0, self.remote_w - 1), inset))
            self._fy = fraction * max(0, self.remote_h - 1)
        elif hit_edge == "top":
            self._fx = fraction * max(0, self.remote_w - 1)
            self._fy = float(max(0, self.remote_h - 1 - inset))
        else:  # bottom
            self._fx = fraction * max(0, self.remote_w - 1)
            self._fy = float(min(max(0, self.remote_h - 1), inset))
        self.remote_x = int(round(self._fx))
        self.remote_y = int(round(self._fy))
        return Decision("enter", self.remote_x, self.remote_y, edge=hit_edge)

    def _move_on_remote(self, dx: float, dy: float, fresh: bool) -> Decision:
        """Track the pointer on the remote screen, and notice it returning through
        the edge facing the Mac."""
        edge = self.active_edge or self.edge
        max_rx = max(0, self.remote_w - 1)
        max_ry = max(0, self.remote_h - 1)

        if fresh:
            if edge == "left":
                self._may_exit = self.remote_x >= max_rx
            elif edge == "right":
                self._may_exit = self.remote_x <= 0
            elif edge == "top":
                self._may_exit = self.remote_y >= max_ry
            else:
                self._may_exit = self.remote_y <= 0
            self._exit_push = 0.0

        self._fx += dx * self.pointer_speed
        self._fy += dy * self.pointer_speed

        overshoot = 0.0
        if edge == "left":
            self._fy = min(max(self._fy, 0.0), float(max_ry))
            if self._fx > max_rx:
                overshoot = self._fx - max_rx
                self._fx = float(max_rx)
            else:
                self._fx = max(self._fx, 0.0)
        elif edge == "right":
            self._fy = min(max(self._fy, 0.0), float(max_ry))
            if self._fx < 0.0:
                overshoot = -self._fx
                self._fx = 0.0
            else:
                self._fx = min(self._fx, float(max_rx))
        elif edge == "top":
            self._fx = min(max(self._fx, 0.0), float(max_rx))
            if self._fy > max_ry:
                overshoot = self._fy - max_ry
                self._fy = float(max_ry)
            else:
                self._fy = max(self._fy, 0.0)
        else:  # bottom
            self._fx = min(max(self._fx, 0.0), float(max_rx))
            if self._fy < 0.0:
                overshoot = -self._fy
                self._fy = 0.0
            else:
                self._fy = min(self._fy, float(max_ry))

        if overshoot > 0.0:
            if self._may_exit:
                self._exit_push += overshoot
                if self._exit_push >= self.edge_push:
                    self.active = False
                    self.active_edge = None
                    self._exit_edge = edge
                    self._candidate_edge = None
                    self._push = 0.0
                    self._exit_push = 0.0
                    self._armed = False
                    self._may_exit = False
                    self.remote_x = int(round(self._fx))
                    self.remote_y = int(round(self._fy))
                    if edge in ("left", "right"):
                        frac = 0.0 if max_ry <= 0 else min(max(self._fy / float(max_ry), 0.0), 1.0)
                        ly = frac * max(self.local_h - 1, 0)
                        lx = (EDGE_BAND + ENTRY_INSET) if edge == "left" else max(0.0, (self.local_w - 1) - EDGE_BAND - ENTRY_INSET)
                    else:
                        frac = 0.0 if max_rx <= 0 else min(max(self._fx / float(max_rx), 0.0), 1.0)
                        lx = frac * max(self.local_w - 1, 0)
                        ly = (EDGE_BAND + ENTRY_INSET) if edge == "top" else max(0.0, (self.local_h - 1) - EDGE_BAND - ENTRY_INSET)
                    return Decision("leave", local_x=lx, local_y=ly, edge=edge)
        else:
            self._may_exit = False
            self._exit_push = 0.0

        self.remote_x = int(round(self._fx))
        self.remote_y = int(round(self._fy))

        return Decision("move", self.remote_x, self.remote_y, edge=edge)


class PermissionError_(RuntimeError):
    """macOS has not granted the access an event tap needs."""


def request_permissions() -> bool:
    """Ask macOS to show its own Accessibility and Input Monitoring prompts.

    Returns whether we already had permission, so a caller can tell "nothing to
    do" from "a dialog just went up".

    The prompts are the only way in: macOS deliberately offers no API to grant
    these, and the dialog is attributed to the running application - so it is
    worth being launched from the .app bundle when this is called, or the grant
    lands on your terminal instead.
    """
    try:
        import Quartz
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )
    except ImportError:
        return False

    try:
        # Passing the prompt option puts up "... would like to control this
        # computer", with a button through to the right settings pane.
        trusted = bool(
            AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        )
    except Exception:
        trusted = False

    listening = False
    try:
        listening = bool(Quartz.CGPreflightListenEventAccess())
        if not listening:
            # Raises the Input Monitoring prompt. Separate from Accessibility,
            # and both are required.
            Quartz.CGRequestListenEventAccess()
    except Exception:
        pass

    return trusted and listening


def permission_report() -> tuple[bool, str]:
    """(ok, human explanation). Never raises, so `doctor` can call it safely."""
    try:
        import Quartz
        from ApplicationServices import AXIsProcessTrusted
    except ImportError as exc:
        return False, (
            f"PyObjC is missing ({exc}). Install it:\n"
            "  .venv/bin/python -m pip install pyobjc-framework-Quartz"
        )

    trusted = bool(AXIsProcessTrusted())
    listening = bool(Quartz.CGPreflightListenEventAccess())
    if trusted and listening:
        return True, "Accessibility and Input Monitoring are both granted"

    missing = []
    if not trusted:
        missing.append("Accessibility")
    if not listening:
        missing.append("Input Monitoring")
    return False, (
        f"macOS has not granted: {', '.join(missing)}.\n"
        "  Open System Settings > Privacy & Security, and add MacWinShare under\n"
        "  both Accessibility and Input Monitoring, then restart the daemon.\n"
        "  Grant it to ~/Applications/MacWinShare.app - the app the login item runs.\n"
        "  macOS does not allow an app to grant itself these; it has to be you."
    )


class MacController:
    """Captures mouse and keyboard on macOS and forwards them to a peer."""

    def __init__(
        self,
        send,
        edge_push: float = DEFAULT_EDGE_PUSH,
        corner_margin: float = DEFAULT_CORNER_MARGIN,
        gesture_gap: float = GESTURE_GAP,
        pointer_speed: float = DEFAULT_POINTER_SPEED,
        normalise_keys: bool = True,
        scroll_speed: float = 1.0,
        zoom_speed: float = 1.0,
        can_cross=None,
        on_dictation=None,
        edge: str = "left",
        edges_provider=None,
        on_edge_change=None,
        display_id: str = "",
    ) -> None:
        """`send` takes a protocol Message and delivers it to the controlled peer.

        `can_cross` answers whether a peer that accepts control is connected
        right now; when it says no, pushing into the edge does nothing.
        `on_dictation` receives `(text, baseline_text)` when local Fn voice
        dictation produces a transcript while the remote peer has control.
        """
        self._blocked_logged_at = float("-inf")
        self.normalise_keys = bool(normalise_keys)
        self._scroll = ScrollAccumulator(speed=scroll_speed)
        self._zoom = ZoomAccumulator(speed=zoom_speed)
        self._send = send
        self._on_dictation = on_dictation
        self._on_edge_change = on_edge_change
        self.log = logger()
        self._stop = threading.Event()
        self._runloop = None
        #: The suppressing tap, enabled only while a peer has control.
        self._tap = None
        #: The listen-only tap that notices the pointer pushing into the edge.
        self._watch_tap = None
        #: AppKit monitor for pinch and smart-zoom.  Keep the opaque token: the
        #: monitor remains installed until it is explicitly removed.
        self._gesture_monitor = None
        #: Where the Mac's pointer is held while the remote machine has control.
        self._park: tuple[float, float] | None = None

        import AppKit
        import Foundation
        import Quartz

        self._q = Quartz
        #: Needed to read a pinch: the amount lives on NSEvent, not CGEvent.
        self._appkit = AppKit
        self._foundation = Foundation
        self._dictation = DictationState()
        self._dictation_lock = threading.Lock()
        self._dictation_sink = MacDictationSink(AppKit, self.log)
        self._display_id = display_id or ""
        from .displays import resolve_display

        disp = resolve_display(self._display_id)
        if disp is not None:
            self._origin_x, self._origin_y = disp.x, disp.y
            local_size = (disp.width, disp.height)
        else:
            bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            self._origin_x = int(bounds.origin.x)
            self._origin_y = int(bounds.origin.y)
            local_size = (int(bounds.size.width), int(bounds.size.height))
        self.state = EdgeState(
            local_size=local_size,
            remote_size=(1920, 1080),  # replaced by the peer's real geometry
            edge_push=edge_push,
            corner_margin=corner_margin,
            gesture_gap=gesture_gap,
            pointer_speed=pointer_speed,
            can_cross=can_cross,
            edge=edge,
            edges_provider=edges_provider,
        )

        self._outbox: deque = deque()
        self._outbox_ready = threading.Condition()
        self._sender = None

    # -- public ------------------------------------------------------------

    def set_remote_size(self, width: int, height: int) -> None:
        self.state.set_remote_size(width, height)
        self.log.info("remote screen is %dx%d", width, height)

    def set_edge(self, edge: str) -> None:
        self.state.set_edge(edge)
        self.log.info("cursor crossing edge set to %s", self.state.edge)

    def set_display(self, display_id: str) -> None:
        self._display_id = display_id or ""
        from .displays import resolve_display

        disp = resolve_display(self._display_id)
        if disp is not None:
            self._origin_x, self._origin_y = disp.x, disp.y
            self.state.local_w = max(1, int(disp.width))
            self.state.local_h = max(1, int(disp.height))
            self.log.info(
                "primary input display set to %s (%dx%d at %d,%d)",
                disp.name,
                disp.width,
                disp.height,
                disp.x,
                disp.y,
            )

    def set_pointer_speed(self, speed: float) -> None:
        self.state.pointer_speed = min(max(float(speed), MIN_POINTER_SPEED), MAX_POINTER_SPEED)

    def set_scroll_speed(self, speed: float) -> None:
        self._scroll.speed = min(max(float(speed), 0.1), 10.0)

    @property
    def active(self) -> bool:
        return self.state.active

    def start(self) -> None:
        ok, why = permission_report()
        if not ok:
            # Put the system dialogs up rather than only complaining in a log
            # the user has no reason to be reading.
            request_permissions()
            raise PermissionError_(
                why + "\n  A permission prompt has been requested; if you did not\n"
                "  see one, open the panes above by hand. Then restart the daemon."
            )
        self._sender = threading.Thread(
            target=self._send_loop, name="input-sender", daemon=True
        )
        self._sender.start()
        self._install_gesture_monitor()
        threading.Thread(target=self._run_tap, name="input-tap", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self.state.active:
            self._release()
        sink = getattr(self, "_dictation_sink", None)
        if sink is not None:
            sink.deactivate()
        with self._outbox_ready:
            self._outbox_ready.notify_all()
        if self._runloop is not None:
            self._q.CFRunLoopStop(self._runloop)
        if self._gesture_monitor is not None:
            try:
                self._appkit.NSEvent.removeMonitor_(self._gesture_monitor)
            except Exception:
                self.log.debug("could not remove gesture monitor", exc_info=True)
            self._gesture_monitor = None

    # -- sending -----------------------------------------------------------

    def _enqueue(self, msg) -> None:
        with self._outbox_ready:
            # Coalesce: a queued move that nobody has sent yet is worthless once
            # a newer position exists. Keeps latency flat if the link stalls.
            if (
                msg.header.get("ev") == events.MOVE
                and self._outbox
                and self._outbox[-1].header.get("ev") == events.MOVE
            ):
                self._outbox[-1] = msg
            else:
                self._outbox.append(msg)
            self._outbox_ready.notify()

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            with self._outbox_ready:
                while not self._outbox and not self._stop.is_set():
                    self._outbox_ready.wait(0.5)
                if self._stop.is_set():
                    return
                msg = self._outbox.popleft()
            try:
                self._send(msg)
            except Exception as exc:
                # The link died with control on the other machine. Give the Mac
                # its input back rather than leaving the user stranded.
                self.log.warning("input link failed (%s); releasing control", exc)
                if self.state.active:
                    self._release()

    # -- tap ---------------------------------------------------------------

    def _event_mask(self) -> int:
        Q = self._q
        types = (
            Q.kCGEventMouseMoved,
            Q.kCGEventLeftMouseDragged,
            Q.kCGEventRightMouseDragged,
            Q.kCGEventOtherMouseDragged,
            Q.kCGEventLeftMouseDown,
            Q.kCGEventLeftMouseUp,
            Q.kCGEventRightMouseDown,
            Q.kCGEventRightMouseUp,
            Q.kCGEventOtherMouseDown,
            Q.kCGEventOtherMouseUp,
            Q.kCGEventScrollWheel,
            Q.kCGEventKeyDown,
            Q.kCGEventKeyUp,
            Q.kCGEventFlagsChanged,
        )
        mask = 0
        for t in types:
            mask |= Q.CGEventMaskBit(t)
        return mask

    def _install_gesture_monitor(self) -> None:
        """Observe AppKit-only pinch gestures while we control a peer.

        Gesture events are dispatched as ``NSEvent`` objects to the foreground
        application, rather than as ``CGEvent`` objects through an event tap.
        Creating the shared application and retaining the monitor token lets a
        background MacWinShare process observe them globally.  ``Node.run``
        pumps the AppKit run loop so callbacks have a chance to run.
        """
        mask = 0
        for event_type in (
            NS_EVENT_MAGNIFY,
            NS_EVENT_SMART_MAGNIFY,
            NS_EVENT_BEGIN_GESTURE,
            NS_EVENT_END_GESTURE,
        ):
            mask |= 1 << event_type
        try:
            self._appkit.NSApplication.sharedApplication()
            self._gesture_monitor = (
                self._appkit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                    mask, self._on_gesture_event
                )
            )
            if self._gesture_monitor is None:
                self.log.warning("could not install trackpad gesture monitor")
            else:
                self.log.info("trackpad pinch forwarding armed")
        except Exception:
            # Mouse and keyboard sharing still work if AppKit refuses a monitor.
            self.log.exception("could not install trackpad gesture monitor")

    def pump_events(self) -> None:
        """Pump AppKit events and drive the dictation sink on the main thread."""
        AK = getattr(self, "_appkit", None)
        F = getattr(self, "_foundation", None)
        if AK is None or F is None:
            return
        try:
            app = AK.NSApplication.sharedApplication()
            while True:
                ev = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    AK.NSEventMaskAny,
                    None,
                    AK.NSDefaultRunLoopMode,
                    True,
                )
                if ev is None:
                    break
                app.sendEvent_(ev)
            if self._gesture_monitor is not None:
                F.NSRunLoop.currentRunLoop().runMode_beforeDate_(
                    AK.NSDefaultRunLoopMode,
                    F.NSDate.dateWithTimeIntervalSinceNow_(0.0),
                )
        except Exception:
            self.log.debug("could not pump AppKit events", exc_info=True)

        self._pump_dictation()

    def _read_pasteboard(self) -> tuple[int, str]:
        AK = getattr(self, "_appkit", None)
        if AK is None:
            return (0, "")
        try:
            pb = AK.NSPasteboard.generalPasteboard()
            count = int(pb.changeCount())
            text = pb.stringForType_(AK.NSPasteboardTypeString)
            return (count, str(text) if text is not None else "")
        except Exception:
            return (0, "")

    def _pump_dictation(self) -> None:
        dictation = getattr(self, "_dictation", None)
        sink = getattr(self, "_dictation_sink", None)
        if dictation is None:
            return

        deliver: tuple[str, str] | None = None
        with self._dictation_lock:
            armed = dictation.tick() and self.state.active
            utterance_id = dictation.utterance_id

        if armed:
            if sink is not None and (not sink.active or sink.utterance_id != utterance_id):
                sink.activate(utterance_id)
            sink_text = sink.poll_text() if sink is not None else ""
            pb_count, pb_text = self._read_pasteboard()
            with self._dictation_lock:
                if sink_text:
                    deliver = dictation.on_sink_text(sink_text)
                if deliver is None:
                    deliver = dictation.on_clipboard(pb_count, pb_text)
                still_armed = dictation.armed and self.state.active
            if not still_armed and sink is not None and sink.active:
                sink.deactivate()
        elif sink is not None and sink.active:
            sink.deactivate()

        if deliver is not None and self._on_dictation is not None:
            text, baseline_text = deliver
            threading.Thread(
                target=self._deliver_dictation_safe,
                args=(text, baseline_text),
                name="dictation-deliver",
                daemon=True,
            ).start()

    def _deliver_dictation_safe(self, text: str, baseline_text: str) -> None:
        try:
            self._on_dictation(text, baseline_text)
        except Exception:
            self.log.exception("could not deliver dictated text to remote peer")

    def _move_mask(self) -> int:
        Q = self._q
        mask = 0
        for t in (
            Q.kCGEventMouseMoved,
            Q.kCGEventLeftMouseDragged,
            Q.kCGEventRightMouseDragged,
            Q.kCGEventOtherMouseDragged,
        ):
            mask |= Q.CGEventMaskBit(t)
        return mask

    def _run_tap(self) -> None:
        """Run two taps, because returning an event from Python leaks it.

        PyObjC keeps one reference too many on every ``CGEvent`` a tap callback
        returns, so a daemon that passed every local mouse move through grew by
        gigabytes over a week. Returning ``None`` is free. So while the Mac is in
        local control we watch the pointer with a listen-only tap, whose return
        value the system ignores, and the tap that suppresses input exists only
        while the remote machine has control, when every event is swallowed.
        """
        Q = self._q
        watch = Q.CGEventTapCreate(
            Q.kCGSessionEventTap,
            Q.kCGHeadInsertEventTap,
            Q.kCGEventTapOptionListenOnly,
            self._move_mask(),
            self._on_watch_event,
            None,
        )
        grab = Q.CGEventTapCreate(
            Q.kCGSessionEventTap,
            Q.kCGHeadInsertEventTap,
            Q.kCGEventTapOptionDefault,  # Default, not ListenOnly: we suppress.
            self._event_mask(),
            self._on_event,
            None,
        )
        if not watch or not grab:
            self.log.error(
                "could not create an event tap even though permissions looked "
                "granted; input sharing is off"
            )
            return
        self._watch_tap = watch
        self._tap = grab
        self._runloop = Q.CFRunLoopGetCurrent()
        for tap in (watch, grab):
            source = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
            Q.CFRunLoopAddSource(self._runloop, source, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(grab, False)  # switched on by _grab, off by _release
        Q.CGEventTapEnable(watch, True)
        self.log.info(
            "input sharing armed - push the pointer into the %s edge to cross",
            self.state.edge,
        )
        try:
            Q.CFRunLoopRun()
        finally:
            Q.CGEventTapEnable(watch, False)
            Q.CGEventTapEnable(grab, False)
            if self.state.active:
                self._release()

    # -- cursor ------------------------------------------------------------

    def _grab(self, park_x: float, park_y: float) -> None:
        Q = self._q
        self._park = (park_x, park_y)
        # Do not carry a half-built notch from before the crossing.
        self._scroll.reset()
        # Unhook the pointer from the mouse: deltas keep coming, cursor stays put.
        Q.CGAssociateMouseAndMouseCursorPosition(False)
        # Hide on every display, not just the main one - an external monitor keeps
        # its own cursor otherwise.
        for display in self._displays():
            Q.CGDisplayHideCursor(display)
        self._set_grab_tap(True)

    def _set_grab_tap(self, enabled: bool) -> None:
        """Turn the suppressing tap on for a crossing and off again afterwards."""
        if self._tap is not None:
            self._q.CGEventTapEnable(self._tap, enabled)

    def _pin_cursor(self) -> None:
        """Hold the Mac's pointer still while the remote machine has control.

        Unhooking the pointer should be enough on its own, but hiding and
        unhooking are both documented as unreliable from a background
        application, and a pointer that keeps tracking your hand across the Mac
        while you are working on the other machine is the single most confusing
        thing this feature can do. Warping it back on every event costs nothing
        and does not feed back into our own tap, because we work from HID deltas
        and a warp produces none.
        """
        if self._park is None:
            return
        Q = self._q
        Q.CGWarpMouseCursorPosition(Q.CGPointMake(self._park[0], self._park[1]))

    def _displays(self) -> tuple:
        Q = self._q
        try:
            err, active, count = Q.CGGetActiveDisplayList(16, None, None)
            if not err and count:
                return tuple(active[:count])
        except Exception:
            pass
        return (Q.CGMainDisplayID(),)

    def _release(self, local_x: float | None = None, local_y: float | None = None) -> None:
        Q = self._q
        self.state.release()
        dictation = getattr(self, "_dictation", None)
        if dictation is not None:
            with self._dictation_lock:
                dictation.reset()
        self._park = None
        self._set_grab_tap(False)
        Q.CGAssociateMouseAndMouseCursorPosition(True)
        if local_x is not None and local_y is not None:
            Q.CGWarpMouseCursorPosition(Q.CGPointMake(local_x, local_y))
        for display in self._displays():
            Q.CGDisplayShowCursor(display)

    # -- the callback ------------------------------------------------------

    def _on_watch_event(self, proxy, etype, event, refcon):
        """Notice the pointer pushing into the edge while the Mac has control.

        Always returns None: this tap is listen-only, so the value is ignored,
        and handing the event back would leak it (see ``_run_tap``).
        """
        Q = self._q
        try:
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                if self._watch_tap is not None and not self._stop.is_set():
                    self.log.warning("event tap was disabled by the system; re-enabling")
                    Q.CGEventTapEnable(self._watch_tap, True)
            elif not self.state.active:
                self._on_mouse_move(etype, event)
        except Exception:
            self.log.exception("input watch callback failed")
        return None

    def _on_event(self, proxy, etype, event, refcon):
        """Swallow and forward every input event while a peer has control."""
        Q = self._q
        try:
            # A tap that overran its deadline is dead until re-enabled.
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                # Switching this tap off ourselves is announced here too, so an
                # idle tap must leave itself alone: answering that announcement
                # with another disable is announced again, without end.
                if self.state.active and self._tap is not None:
                    self.log.warning("event tap was disabled by the system; re-enabling")
                    Q.CGEventTapEnable(self._tap, True)
                return None

            if not self.state.active:
                # Only reachable for an event already queued when control came
                # home and this tap was switched off. Let it through; the watch
                # tap owns the pointer while the Mac is in control.
                return event

            if etype in (
                Q.kCGEventMouseMoved,
                Q.kCGEventLeftMouseDragged,
                Q.kCGEventRightMouseDragged,
                Q.kCGEventOtherMouseDragged,
            ):
                return self._on_mouse_move(etype, event)

            if etype in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp):
                self._enqueue(
                    events.button(events.BUTTON_LEFT, etype == Q.kCGEventLeftMouseDown)
                )
                return None
            if etype in (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp):
                self._enqueue(
                    events.button(events.BUTTON_RIGHT, etype == Q.kCGEventRightMouseDown)
                )
                return None
            if etype in (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp):
                self._enqueue(
                    events.button(events.BUTTON_MIDDLE, etype == Q.kCGEventOtherMouseDown)
                )
                return None
            if etype == Q.kCGEventScrollWheel:
                notches = self._scroll.feed(
                    point_dx=Q.CGEventGetIntegerValueField(
                        event, Q.kCGScrollWheelEventPointDeltaAxis2
                    ),
                    point_dy=Q.CGEventGetIntegerValueField(
                        event, Q.kCGScrollWheelEventPointDeltaAxis1
                    ),
                    line_dx=Q.CGEventGetIntegerValueField(
                        event, Q.kCGScrollWheelEventDeltaAxis2
                    ),
                    line_dy=Q.CGEventGetIntegerValueField(
                        event, Q.kCGScrollWheelEventDeltaAxis1
                    ),
                    continuous=bool(
                        Q.CGEventGetIntegerValueField(
                            event, Q.kCGScrollWheelEventIsContinuous
                        )
                    ),
                )
                if notches is not None:
                    self._enqueue(events.wheel(notches[0], notches[1]))
                return None
            if etype in (Q.kCGEventKeyDown, Q.kCGEventKeyUp):
                if self._should_swallow_synthetic_event(event):
                    return None
                kc = int(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode))
                if self._relay_helper_paste(event, kc, etype == Q.kCGEventKeyDown):
                    return None
                if etype == Q.kCGEventKeyDown:
                    dictation = getattr(self, "_dictation", None)
                    if dictation is not None:
                        with self._dictation_lock:
                            dictation.on_physical_key(kc)
                self._enqueue(events.key(kc, etype == Q.kCGEventKeyDown))
                return None
            if etype == Q.kCGEventFlagsChanged:
                kc = int(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode))
                if kc == MAC_FUNCTION:
                    self._on_fn_flag(event)
                    # Let Fn/Globe reach macOS so local voice-dictation tools
                    # (Wispr Flow, macOS Dictation) detect hold and double-tap lock.
                    return event
                if self._should_swallow_synthetic_event(event):
                    return None
                self._on_flags_changed(event)
                return None

            return None
        except Exception:
            # Never let an exception escape into the tap: macOS would tear it
            # down and the user would lose their mouse mid-gesture.
            self.log.exception("input tap callback failed; releasing control")
            try:
                if self.state.active:
                    self._release()
            except Exception:
                pass
            return event

    def _on_mouse_move(self, etype, event):
        Q = self._q
        dx = Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaX)
        dy = Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaY)
        loc = Q.CGEventGetLocation(event)
        ox = getattr(self, "_origin_x", 0)
        oy = getattr(self, "_origin_y", 0)

        decision = self.state.handle_move(loc.x - ox, loc.y - oy, dx, dy)

        if decision.action == "pass":
            return event
        if decision.action == "blocked":
            now = time.monotonic()
            if now - self._blocked_logged_at > 60:
                self._blocked_logged_at = now
                self.log.info("edge reached, but no connected machine accepts control")
            return event
        if decision.action == "enter":
            on_edge_change = getattr(self, "_on_edge_change", None)
            if on_edge_change is not None:
                try:
                    on_edge_change(decision.edge or self.state.edge)
                except Exception:
                    self.log.debug("on_edge_change callback failed", exc_info=True)
            self._grab(loc.x, loc.y)
            self.log.info(
                "control moved to the remote machine via %s edge (Mac shortcuts %s)",
                decision.edge or self.state.edge,
                "translated" if self.normalise_keys else "sent as-is",
            )
            self._enqueue(
                events.enter(
                    decision.x, decision.y, normalise_keys=self.normalise_keys
                )
            )
            return None
        if decision.action == "move":
            self._pin_cursor()
            self._enqueue(events.move(decision.x, decision.y))
            return None
        if decision.action == "leave":
            # Tell the remote first, so it releases any keys still held.
            self._enqueue(events.leave())
            self._release(decision.local_x + ox, decision.local_y + oy)
            self.log.info("control returned to this Mac")
            return None
        return event

    def _on_gesture_event(self, event) -> None:
        """Forward an AppKit pinch event while a peer has control.

        A global NSEvent monitor is observational by design, so macOS may also
        deliver the gesture to whatever is visible on the Mac.  The Quartz tap
        still suppresses all CGEvent-based mouse, keyboard, and scroll input.
        """
        if self._stop.is_set() or not self.state.active:
            return
        try:
            etype = int(event.type())
        except Exception:
            self.log.debug("could not identify trackpad gesture", exc_info=True)
            return
        if etype == NS_EVENT_BEGIN_GESTURE:
            self._zoom.reset()
            return
        if etype in (NS_EVENT_MAGNIFY, NS_EVENT_SMART_MAGNIFY):
            self._forward_magnify(etype, event)

    def _forward_magnify(self, etype, event) -> None:
        """Turn one AppKit magnify event into remote zoom steps."""
        if etype == NS_EVENT_SMART_MAGNIFY:
            # Two-finger double tap: one discrete "zoom to this".
            self._enqueue(events.zoom(SMART_ZOOM_NOTCHES))
            return

        magnification = 0.0
        try:
            magnification = float(event.magnification())
        except Exception:
            self.log.debug("could not read the pinch amount", exc_info=True)

        notches = self._zoom.feed(magnification)
        if notches:
            self._enqueue(events.zoom(notches))

    def _should_swallow_synthetic_event(self, event) -> bool:
        """Swallow synthetic Cmd+V / keystrokes posted by local dictation helpers
        while remote dictation is active, so raw keys never race ahead of CLIP."""
        dictation = getattr(self, "_dictation", None)
        if dictation is None:
            return False
        Q = self._q
        field = getattr(Q, "kCGEventSourceUnixProcessID", CG_EVENT_SOURCE_UNIX_PID)
        source_pid = int(Q.CGEventGetIntegerValueField(event, field))
        if source_pid == 0:
            return False
        with self._dictation_lock:
            return dictation.should_swallow_synthetic

    def _relay_helper_paste(self, event, kc: int, down: bool) -> bool:
        """Turn a local app's synthetic Cmd+V into a paste on the remote peer.

        Dictation tools (Wispr Flow, Superwhisper, ...) and text expanders put
        their text on the Mac clipboard and post Cmd+V with the Command bit in
        the key event's own flags, without any Command FlagsChanged. Forwarded
        as-is that reaches Windows as a bare "v". This path does not depend on
        seeing Fn (Wispr Flow 1.6 stopped letting Fn reach our session tap):
        it reads the clipboard the helper just set and sends CLIP + PASTE.
        Returns True when the event was handled and must be swallowed.
        """
        if kc != MAC_V:
            return False
        if not down:
            if getattr(self, "_helper_paste_held", False):
                self._helper_paste_held = False
                return True
            return False

        Q = self._q
        flags = int(Q.CGEventGetFlags(event))
        if not flags & CG_FLAG_COMMAND or flags & CG_FLAG_CONTROL:
            return False
        field = getattr(Q, "kCGEventSourceUnixProcessID", CG_EVENT_SOURCE_UNIX_PID)
        source_pid = int(Q.CGEventGetIntegerValueField(event, field))
        if source_pid == 0 or source_pid == os.getpid():
            return False  # a real keyboard Cmd+V travels the normal key path

        self._helper_paste_held = True
        _count, text = self._read_pasteboard()
        baseline = None
        dictation = getattr(self, "_dictation", None)
        if dictation is not None:
            with self._dictation_lock:
                phase = dictation.phase
                baseline = dictation.on_helper_paste()
        else:
            phase = "none"
        self.log.debug(
            "synthetic Cmd+V from pid %s (flags %#x, dictation %s, %d chars)",
            source_pid, flags, phase, len(text),
        )
        on_dictation = getattr(self, "_on_dictation", None)
        if text and on_dictation is not None:
            threading.Thread(
                target=self._deliver_dictation_safe,
                args=(text, baseline or ""),
                name="helper-paste-deliver",
                daemon=True,
            ).start()
        else:
            # Not text (an image, files): paste whatever the peer already has.
            self._enqueue(events.paste())
        return True

    def _on_fn_flag(self, event) -> None:
        dictation = getattr(self, "_dictation", None)
        if dictation is None:
            return
        Q = self._q
        flags = int(Q.CGEventGetFlags(event))
        down = bool(flags & MODIFIER_MASKS[MAC_FUNCTION])
        need_base = False
        if down:
            with self._dictation_lock:
                need_base = dictation.needs_baseline()
        count, text = self._read_pasteboard() if need_base else (0, "")
        with self._dictation_lock:
            dictation.on_fn(down, baseline_count=count, baseline_text=text)

    def _on_flags_changed(self, event) -> None:
        """Turn a modifier bitmask change into a key up or down.

        macOS does not send key events for Shift, Control, Option and Command -
        it reports the new state of every modifier at once. Which physical key
        moved comes from the event's keycode; whether it went down or up comes
        from whether its bit is now set.
        """
        Q = self._q
        kc = int(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode))
        flags = int(Q.CGEventGetFlags(event))

        side = MODIFIER_SIDE_MASKS.get(kc)
        if side is not None:
            down = bool(flags & side)
        elif kc in MODIFIER_MASKS:
            down = bool(flags & MODIFIER_MASKS[kc])
        else:
            return

        # Caps Lock is a toggle, not a held key: send a tap so the remote's own
        # lock state follows ours instead of latching on.
        if kc == MAC_CAPSLOCK:
            self._enqueue(events.key(kc, True))
            self._enqueue(events.key(kc, False))
            return
        self._enqueue(events.key(kc, down))
