"""Keyboard and mouse forwarding between machines - a cross-platform software KVM.

Push the pointer off any configured edge of the Primary machine's screen and it
appears on the controlled device, which then receives every keystroke and mouse
movement until the pointer comes back.

Any supported machine can act as the **Primary controller** or as a **controlled
device** (switching roles live without re-pairing):

  controller   captures input and suppresses it locally  (macOS: controller.py,
                                                          Windows: win_controller.py)
  controlled   replays what it receives                  (Windows: injector.py,
                                                          macOS: mac_injector.py,
                                                          Linux: linux_injector.py,
                                                          Android: RemoteControlService)

Both travel over the encrypted connection the clipboard already uses, so
pairing, encryption and discovery are inherited rather than rebuilt.
"""

from __future__ import annotations

# Kept free of platform imports on purpose: this package is imported on every
# platform, while Quartz only exists on macOS and SendInput/hooks on Windows.
from . import displays, events, keymap  # noqa: F401
from .displays import DisplayInfo, list_displays, resolve_display

__all__ = [
    "DisplayInfo",
    "displays",
    "events",
    "keymap",
    "get_controller",
    "get_injector",
    "list_displays",
    "resolve_display",
]


def get_controller(*args, **kwargs):
    """The capture side for this platform, or raise if it cannot control."""
    from ..util import current_platform

    plat = current_platform()
    if plat == "macos":
        from .controller import MacController

        return MacController(*args, **kwargs)
    if plat == "windows":
        from .win_controller import WindowsController

        return WindowsController(*args, **kwargs)
    raise RuntimeError(
        f"input sharing cannot be driven from {plat} yet — set a Mac or Windows PC as Primary, "
        "or let this machine be controlled as a secondary display."
    )


def get_injector(*args, **kwargs):
    """The replay side for this platform, or raise if it cannot be controlled."""
    from ..util import current_platform

    plat = current_platform()
    if plat == "windows":
        from .injector import WindowsInjector

        return WindowsInjector(*args, **kwargs)
    if plat == "macos":
        from .mac_injector import MacInjector

        return MacInjector(*args, **kwargs)
    if plat == "linux":
        from .linux_injector import LinuxInjector

        return LinuxInjector(*args, **kwargs)
    raise RuntimeError(
        f"remote control replay is not available on {plat}."
    )
