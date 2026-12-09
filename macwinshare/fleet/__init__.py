"""MacWinShare Fleet: full remote control of your other machines from this Mac.

Every device runs a stock SSH server, set up once by the enrollment package
(``mws fleet enroll``). This package is the Mac side: the device registry, the
SSH plumbing, and the commands behind ``mws fleet``.

See docs/FLEET.md.
"""

from __future__ import annotations

from pathlib import Path

DEVICE_DIR = Path(__file__).resolve().parent / "device"


def device_script(name: str) -> str:
    """Text of a script that runs on the devices (``device/<name>``)."""
    return (DEVICE_DIR / name).read_text(encoding="utf-8")
