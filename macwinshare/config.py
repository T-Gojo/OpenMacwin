"""Persistent configuration, stored as JSON in ~/.macwinshare/config.json."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .util import default_device_name, home_dir, new_device_id

TCP_PORT = 45789
UDP_PORT = 45788

CONFIG_NAME = "config.json"


@dataclass
class Config:
    device_id: str = field(default_factory=new_device_id)
    device_name: str = field(default_factory=default_device_name)

    # Shared pairing secret. Every device in the group must have the same value.
    secret: str = ""

    tcp_port: int = TCP_PORT
    udp_port: int = UDP_PORT

    # What to sync, in each direction.
    sync_text: bool = True
    sync_images: bool = True
    sync_files: bool = True
    send_enabled: bool = True
    receive_enabled: bool = True

    # Paused from the menu bar: nothing is sent or applied until resumed.
    # Unlike send_enabled/receive_enabled this is meant to flip often.
    clipboard_paused: bool = False

    # Clipboard poll interval, seconds. The poll itself is a cheap counter read.
    poll_interval: float = 0.25

    # Refuse payloads bigger than this. Whole payload is held in memory twice.
    max_payload_mb: int = 128

    # Statically configured peers, as "host" or "host:port". Discovery finds the
    # rest automatically; this is for subnets where broadcast is blocked.
    peers: list[str] = field(default_factory=list)

    # Don't announce or accept anything outside these CIDRs when set.
    allow_networks: list[str] = field(default_factory=list)

    # Keyboard and mouse forwarding (the software KVM). Off by default: it needs
    # macOS Accessibility and Input Monitoring granted by hand, and it takes over
    # your pointer, so it should never switch itself on behind your back.
    input_share_enabled: bool = False

    # Which edge of this device's display crosses onto the controlled computer
    # ("left", "right", "top", or "bottom"), which peer id/name is preferred
    # when more than one controllable computer is connected, which device in
    # the workspace is the Primary controller ("" or this device_id = local),
    # and which local physical monitor id triggers crossing ("" = OS primary).
    input_edge: str = "left"
    input_target: str = ""
    primary_device: str = ""
    input_display: str = ""

    # Saved positions on the Mac app's Display Arrangement stage, keyed by device
    # id or name: {"edge": "left"|"right"|"top"|"bottom", "offset": float}.
    display_layout: dict = field(default_factory=dict)

    # How hard the pointer must push into the screen edge before control crosses,
    # in pixels. Higher means fewer accidental crossings when you reach for
    # something near the edge.
    input_edge_push: float = 14.0

    # Pixels excluded at the top and bottom of the crossing edge. The top-left
    # corner is the Apple menu and the bottom-left is usually the Dock, and
    # reaching for either drives the pointer hard into the edge without meaning
    # to leave the machine. Set to 0 to make the whole edge live.
    input_corner_margin: float = 80.0

    # Seconds of stillness that separate one movement from the next. Crossing
    # takes two: one to reach the edge, then a second that starts with the
    # pointer already there. Raise it if a crossing takes two tries; lower it if
    # pausing briefly mid-sweep lets the pointer escape.
    input_gesture_gap: float = 0.15

    # Scroll speed on the remote screen. Windows scrolls in whole wheel notches
    # while a trackpad reports continuous pixel movement, so trackpad scrolling is
    # accumulated and converted; this scales how much travel makes one notch.
    # Lower is slower. A real mouse wheel is unaffected at 1.0: one click stays
    # one notch.
    input_scroll_speed: float = 1.0

    # Pinch-to-zoom speed on the remote screen. Windows has no pinch gesture, so a
    # pinch is converted into Ctrl+wheel zoom steps; this scales how much pinching
    # makes one step. Lower is slower.
    input_zoom_speed: float = 1.0

    # Translate Mac keyboard shortcuts into their Windows equivalents, so the
    # MacBook keyboard keeps working the way your hands expect. Cmd+C and friends
    # work regardless (Command is mapped onto Control); this covers the ones that
    # need a different key entirely, like Cmd+Left for line start and Cmd+Tab for
    # switching apps. Sent to the other machine on every crossing, so this is the
    # only place it needs setting.
    input_normalise_keys: bool = True

    # How far the pointer travels on the remote screen per unit of hand movement.
    # 1.0 is one-to-one, which feels slow when the remote screen is larger than
    # this one. The remote machine's own pointer speed settings cannot help,
    # because positions are sent as absolute coordinates. Clamped to 0.1 - 10.
    input_pointer_speed: float = 1.0

    # Accept remote control of this machine. Independent of input_share_enabled,
    # which governs whether this machine *drives* another one.
    input_accept: bool = True

    verbose: bool = False

    @property
    def max_payload_bytes(self) -> int:
        return max(1, self.max_payload_mb) * 1024 * 1024


def config_path() -> Path:
    return home_dir() / CONFIG_NAME


def generate_secret() -> str:
    """A pairing secret that is short enough to retype but not guessable."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alikes
    raw = "".join(secrets.choice(alphabet) for _ in range(20))
    return "-".join(raw[i : i + 5] for i in range(0, 20, 5))


def load_config() -> Config:
    path = config_path()
    if not path.exists():
        cfg = Config()
        cfg.secret = generate_secret()
        save_config(cfg)
        return cfg

    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    known = {f for f in Config.__dataclass_fields__}
    cfg = Config(**{k: v for k, v in data.items() if k in known})

    if not cfg.secret:
        cfg.secret = generate_secret()
        save_config(cfg)
    return cfg


def save_config(cfg: Config) -> None:
    path = config_path()
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(asdict(cfg), fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)  # the secret lives here
    except OSError:
        pass
