"""Cross-platform monitor discovery for choosing the primary input display.

Lets a user with multiple displays choose *which* physical monitor triggers
cursor edge-crossing (when controlling) or receives remote pointer entry
(when controlled). Works on macOS (Quartz), Windows (Win32 EnumDisplayMonitors),
and Linux (xrandr), falling back gracefully when headless.
"""

from __future__ import annotations

import ctypes
import re
import subprocess
from dataclasses import asdict, dataclass

from ..util import current_platform, logger


@dataclass(frozen=True)
class DisplayInfo:
    id: str
    name: str
    width: int
    height: int
    x: int = 0
    y: int = 0
    primary: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _macos_displays() -> list[DisplayInfo]:
    try:
        import Quartz  # type: ignore
    except ImportError:
        return []
    try:
        err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
        if err != 0 or not ids:
            return []
        main_id = int(Quartz.CGMainDisplayID())
        out: list[DisplayInfo] = []
        for idx, did in enumerate(ids[:count]):
            did_int = int(did)
            bounds = Quartz.CGDisplayBounds(did_int)
            w = max(1, int(bounds.size.width))
            h = max(1, int(bounds.size.height))
            x = int(bounds.origin.x)
            y = int(bounds.origin.y)
            is_main = did_int == main_id
            try:
                builtin = bool(Quartz.CGDisplayIsBuiltin(did_int))
            except Exception:
                builtin = False
            if builtin:
                label = "Built-in Display"
            elif is_main:
                label = f"Primary Display ({idx + 1})"
            else:
                label = f"External Display {idx + 1}"
            out.append(
                DisplayInfo(
                    id=f"display-{did_int}",
                    name=label,
                    width=w,
                    height=h,
                    x=x,
                    y=y,
                    primary=is_main,
                )
            )
        # Primary display first for predictable ordering.
        out.sort(key=lambda d: (not d.primary, d.x, d.y))
        return out
    except Exception as exc:
        logger().debug("could not enumerate macOS displays: %s", exc)
        return []


def _windows_displays() -> list[DisplayInfo]:
    if not hasattr(ctypes, "WinDLL"):
        return []
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        MONITORINFOF_PRIMARY = 0x00000001
        monitors: list[DisplayInfo] = []

        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon, _hdc, _rect, _lparam):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                idx = len(monitors) + 1
                is_primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)
                dev = (info.szDevice or "").replace("\\\\.\\", "").strip() or f"DISPLAY{idx}"
                monitors.append(
                    DisplayInfo(
                        id=dev.lower(),
                        name=f"Display {idx}" + (" (Primary)" if is_primary else ""),
                        width=max(1, int(r.right - r.left)),
                        height=max(1, int(r.bottom - r.top)),
                        x=int(r.left),
                        y=int(r.top),
                        primary=is_primary,
                    )
                )
            return True

        cb = MONITORENUMPROC(_cb)
        user32.EnumDisplayMonitors(0, 0, cb, 0)
        monitors.sort(key=lambda d: (not d.primary, d.x, d.y))
        return monitors
    except Exception as exc:
        logger().debug("could not enumerate Windows displays: %s", exc)
        return []


def parse_xrandr_output(text: str) -> list[DisplayInfo]:
    """Parse `xrandr --query` output into DisplayInfo entries. Testable anywhere."""
    out: list[DisplayInfo] = []
    # Example: "DP-1 connected primary 2560x1440+0+0 (normal ...)"
    pattern = re.compile(
        r"^(\S+)\s+connected\s+(primary\s+)?(\d+)x(\d+)\+(-?\d+)\+(-?\d+)",
        re.MULTILINE,
    )
    for m in pattern.finditer(text or ""):
        name, prim, w, h, x, y = m.groups()
        out.append(
            DisplayInfo(
                id=name.lower(),
                name=name,
                width=max(1, int(w)),
                height=max(1, int(h)),
                x=int(x),
                y=int(y),
                primary=bool(prim),
            )
        )
    if out and not any(d.primary for d in out):
        first = out[0]
        out[0] = DisplayInfo(
            id=first.id,
            name=first.name,
            width=first.width,
            height=first.height,
            x=first.x,
            y=first.y,
            primary=True,
        )
    out.sort(key=lambda d: (not d.primary, d.x, d.y))
    return out


def _linux_displays() -> list[DisplayInfo]:
    try:
        proc = subprocess.run(
            ["xrandr", "--query"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0:
            return parse_xrandr_output(proc.stdout)
    except Exception:
        pass
    return []


def list_displays(platform: str | None = None) -> list[DisplayInfo]:
    """Return all active local monitors, primary first."""
    plat = (platform or current_platform()).lower()
    if plat == "macos":
        found = _macos_displays()
    elif plat == "windows":
        found = _windows_displays()
    elif plat == "linux":
        found = _linux_displays()
    else:
        found = []
    return found


def resolve_display(
    display_id: str | None = None,
    displays: list[DisplayInfo] | None = None,
) -> DisplayInfo | None:
    """Pick the configured display by id/name, or fall back to the OS primary."""
    items = displays if displays is not None else list_displays()
    if not items:
        return None
    wanted = (display_id or "").strip().lower()
    if wanted and wanted not in ("primary", "default", "auto"):
        for d in items:
            if d.id.lower() == wanted or d.name.lower() == wanted:
                return d
    for d in items:
        if d.primary:
            return d
    return items[0]
