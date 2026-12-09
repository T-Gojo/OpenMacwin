"""The MacWinShare daemon.

Each device runs one Node. A Node:

  * announces itself and listens for peers (see discovery.py)
  * keeps one outbound TCP connection per peer, used only for sending
  * accepts inbound connections, used only for receiving

Two one-directional streams per pair is a little more socket than strictly
necessary, but it removes all handshake role negotiation: whoever has something
to say writes it on the stream they own.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import PROTOCOL_VERSION, __version__
from .clipboard import ClipItem, get_backend
from .config import Config, save_config
from .crypto import DecryptError, derive_key
from .inputshare import events as input_events
from .inputshare import list_displays
from .discovery import Discovery, Peer, host_allowed
from .protocol import (
    BYE,
    CAP_CHUNKED_XFER,
    CLIP,
    HELLO,
    INPUT,
    KIND_FILES,
    KIND_IMAGE,
    KIND_TEXT,
    PING,
    PRIMARY,
    XFER_CANCEL,
    XFER_CHUNK,
    XFER_FINISH,
    XFER_START,
    Message,
    PayloadTooLarge,
    ProtocolError,
    encode,
    read_message,
)
from .transfer import TransferTooLarge, measure, pack, pack_to_path, unpack
from .util import current_platform, home_dir, human_bytes, logger, received_dir, sha256

#: Published every couple of seconds for the menu bar.
STATUS_NAME = "status.json"
#: Toggles from the menu bar, consumed once.
REQUESTS_NAME = "requests.json"

CONNECT_TIMEOUT = 4.0
RECONNECT_MIN = 1.0
RECONNECT_MAX = 30.0
KEEPALIVE_EVERY = 10.0
#: How long to remember a payload we wrote to the clipboard ourselves, so our own
#: watcher does not send it straight back to the machine it came from.
#:
#: This only has to outlive one poll - the OS reports our write within a fraction
#: of a second. It used to be a minute, which meant re-copying the same thing
#: inside that minute was silently dropped: copy an address, paste it, copy it
#: again, nothing happens. Anything you copy repeatedly - a password, an email
#: address, a one-time code - hit it constantly.
ECHO_MEMORY_SECONDS = 3.0

#: Window for collapsing identical repeats. One user copy can bump the clipboard
#: counter several times, because some apps publish each flavour of the content
#: separately, and each bump would otherwise be sent. Long enough to absorb that,
#: short enough that a deliberate re-copy a moment later still goes through.
DUPLICATE_WINDOW_SECONDS = 1.0

#: How quickly the clipboard has to snap back to its previous contents for that
#: to count as a restore rather than a copy. Dictation tools (Wispr Flow,
#: Superwhisper, ...) and many text expanders type by putting their text on the
#: clipboard, pressing Cmd/Ctrl+V and then putting back whatever was there
#: before, usually within a second. Sending that restore meant every dictation
#: overwrote the peer's clipboard with something copied long ago.
RESTORE_WINDOW_SECONDS = 2.0


class Connection:
    """An outbound send-only stream to one peer."""

    def __init__(self, peer: Peer, sock: socket.socket) -> None:
        self.peer = peer
        self.sock = sock
        self.lock = threading.Lock()
        self.alive = True

    def send_raw(self, frame: bytes) -> None:
        with self.lock:
            if not self.alive:
                raise ConnectionError("connection is closed")
            self.sock.sendall(frame)

    def close(self) -> None:
        with self.lock:
            self.alive = False
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


class Node:
    def __init__(self, cfg: Config, backend=None) -> None:
        self.cfg = cfg
        self.log = logger()
        self.key = derive_key(cfg.secret)

        # `backend` is injectable so tests can drive a fake clipboard.
        self.backend = backend or get_backend()
        self.log.info("clipboard backend: %s", self.backend.name)

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

        self._conns: dict[str, Connection] = {}
        self._conns_lock = threading.Lock()
        self._connecting: set[str] = set()

        # Fingerprints of clipboard contents we wrote ourselves, so we never
        # bounce a payload back to the device it came from.
        self._echo: dict[str, float] = {}
        self._echo_lock = threading.Lock()
        self._last_sent: str = ""
        self._last_sent_at: float = 0.0
        # The clipboard's last two contents as the watcher saw them, so a
        # paste-and-restore can be told apart from a real copy.
        self._clip_previous: str = ""
        self._clip_current: str = ""
        self._clip_changed_at: float = 0.0

        self.stats = {"sent": 0, "received": 0, "started": time.time()}
        self.last_event = "idle"
        #: The latest clipboard transfer, for the menu bar.
        self.last_transfer: dict | None = None
        #: Why input sharing is not running although it is switched on.
        self.input_error: str | None = None
        self._status_dirty: bool = False

        # Keyboard/mouse forwarding. `controller` captures input on this machine
        # and drives a peer; `injector` replays input a peer sends us. A machine
        # can hold both objects but only one is ever doing anything.
        self.controller = None
        self.injector = None
        # Screen geometry each peer advertised, kept whether or not we have a
        # controller yet, so a HELLO that arrives early is not thrown away.
        self._peer_screens: dict[str, tuple[int, int]] = {}
        #: Feature capabilities advertised by each peer in HELLO.
        self._peer_caps: dict[str, set[str]] = {}
        self._peer_caps_lock = threading.Lock()
        #: The screen size last handed to the controller.
        self._control_size: tuple[int, int] | None = None
        #: Edge currently being controlled when multi-edge routing is active.
        self._active_control_edge: str | None = None

        # Message ID tracking for replay rejection: maps peer_id -> dict of msg_id (str) -> timestamp
        # msg_id is now a UUID string (Android-compatible), not an int
        self._peer_message_ids: dict[str, dict[str, float]] = {}
        self._peer_ids_lock = threading.Lock()
        # How long to remember message IDs for replay detection (seconds)
        self._message_id_memory = 30.0
        # Timestamp tolerance for freshness validation (seconds) - allow 60s skew
        self._timestamp_tolerance = 60.0

        self.discovery = Discovery(
            device_id=cfg.device_id,
            device_name=cfg.device_name,
            platform=current_platform(),
            tcp_port=cfg.tcp_port,
            udp_port=cfg.udp_port,
            key=self.key,
            allow_networks=cfg.allow_networks,
            on_peer=self._on_peer_found,
        )

    # -- lifecycle ---------------------------------------------------------

    def _spawn(self, target, name: str, *args) -> None:
        t = threading.Thread(target=target, name=name, args=args, daemon=True)
        t.start()
        self._threads.append(t)

    def run(self) -> None:
        self.log.info(
            "MacWinShare %s starting as %r (device %s)",
            __version__,
            self.cfg.device_name,
            self.cfg.device_id,
        )
        # Before any networking. Peers are found and dialled within milliseconds,
        # and our outbound HELLO advertises this machine's screen size, which is
        # only known once the injector exists. Starting this afterwards meant the
        # controller silently fell back to a default resolution.
        self._start_input_sharing()

        self._spawn(self._serve_loop, "server")
        self.discovery.start()
        self._spawn(self._static_peer_loop, "static-peers")
        self._spawn(self._keepalive_loop, "keepalive")
        self._spawn(self._status_loop, "status")
        if self.cfg.send_enabled:
            self._spawn(self._watch_clipboard_loop, "clipboard-watch")
        else:
            self.log.info("sending is disabled; running in receive-only mode")

        try:
            while not self._stop.is_set():
                # AppKit delivers global trackpad-gesture monitor callbacks on
                # the main thread.  Keep its run loop responsive without
                # changing the normal daemon's one-second idle behaviour.
                if self.controller is not None:
                    pump = getattr(self.controller, "pump_events", None)
                    if pump is not None:
                        pump()
                    self._stop.wait(0.01)
                else:
                    self._stop.wait(1.0)
        except KeyboardInterrupt:
            self.log.info("interrupted")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        # Stop capturing before anything else: if we are mid-crossing the user
        # has no pointer until this returns their input to them.
        if self.controller is not None:
            try:
                self.controller.stop()
            except Exception:
                self.log.debug("input controller did not stop cleanly", exc_info=True)
        if self.injector is not None:
            try:
                self.injector.release_all()
            except Exception:
                pass
        self.discovery.stop()
        frame = encode(Message(BYE, {"id": self.cfg.device_id}), self.key)
        with self._conns_lock:
            conns = list(self._conns.values())
            self._conns.clear()
        for conn in conns:
            try:
                conn.send_raw(frame)
            except (OSError, ConnectionError):
                pass
            conn.close()
        self.log.info(
            "stopped (sent %d, received %d)", self.stats["sent"], self.stats["received"]
        )

    # -- inbound -----------------------------------------------------------

    def _serve_loop(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("", self.cfg.tcp_port))
        except OSError as exc:
            self.log.error(
                "cannot listen on TCP %d: %s - is another copy already running?",
                self.cfg.tcp_port,
                exc,
            )
            self._stop.set()
            return
        srv.listen(8)
        srv.settimeout(1.0)
        self.log.info("listening on TCP %d", self.cfg.tcp_port)

        try:
            while not self._stop.is_set():
                try:
                    sock, addr = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop.is_set():
                        break
                    continue

                if not host_allowed(addr[0], self.cfg.allow_networks):
                    self.log.warning("refusing connection from %s (not allowed)", addr[0])
                    sock.close()
                    continue
                self._spawn(self._handle_inbound, f"inbound-{addr[0]}", sock, addr)
        finally:
            srv.close()

    def _handle_inbound(self, sock: socket.socket, addr) -> None:
        host = addr[0]
        who = host
        peer_id = None
        sock.settimeout(120.0)
        try:
            while not self._stop.is_set():
                msg = read_message(sock, self.key, self.cfg.max_payload_bytes)

                if msg.type == HELLO:
                    peer_id = msg.get("id") or host
                    who = f"{msg.get('name', host)} [{host}]"
                    self.log.info(
                        "connected: %s (%s, protocol v%s)",
                        who,
                        msg.get("platform", "?"),
                        msg.get("v", "?"),
                    )
                    if msg.get("v") != PROTOCOL_VERSION:
                        self.log.warning(
                            "%s speaks protocol v%s, we speak v%s - upgrade both sides",
                            who,
                            msg.get("v"),
                            PROTOCOL_VERSION,
                        )
                    # A peer that tells us its screen size is one we could drive,
                    # and we need its geometry to place the pointer correctly.
                    self._remember_peer_screen(peer_id, msg.get("screen"), who)
                    if isinstance(msg.get("caps"), (list, tuple, set)):
                        self._record_peer_capabilities(peer_id, msg.get("caps"))
                elif msg.type == CLIP:
                    self._apply_remote_clip(msg, who, peer_id)
                elif msg.type == INPUT:
                    # Gate INPUT through metadata validation
                    if self._accept_message_metadata(msg, who, peer_id):
                        self._apply_remote_input(msg, who)
                elif msg.type == PRIMARY:
                    if self._accept_message_metadata(msg, who, peer_id):
                        self._apply_remote_primary(msg, who)
                elif msg.type == PING:
                    pass  # liveness only; nothing to answer on a one-way stream
                elif msg.type == BYE:
                    self.log.info("%s said goodbye", who)
                    break
                elif msg.type in (XFER_START, XFER_CHUNK, XFER_FINISH, XFER_CANCEL):
                    # Gate XFER_* messages through metadata validation
                    if self._accept_message_metadata(msg, who, peer_id):
                        self._apply_chunked_xfer(msg, who, peer_id)
                else:
                    self.log.debug("ignoring unknown message type %r from %s", msg.type, who)

        except DecryptError:
            self.log.warning(
                "rejected traffic from %s: wrong pairing secret. "
                "Run 'macwinshare pair' on both devices.",
                host,
            )
        except PayloadTooLarge as exc:
            self.log.warning("%s tried to send too much: %s", who, exc)
        except (ConnectionError, socket.timeout, OSError):
            self.log.debug("inbound connection from %s ended", who)
        except ProtocolError as exc:
            self.log.warning("protocol error from %s: %s", host, exc)
        except Exception:
            self.log.exception("inbound handler for %s crashed", who)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    # -- outbound ----------------------------------------------------------

    def _on_peer_found(self, peer: Peer) -> None:
        if peer.role == "continuity":
            # An old Continuity app may still share the mesh; it takes no
            # clipboard, so a link to it would push every copy into a node
            # that discards it.
            return
        with self._conns_lock:
            existing = self._conns.get(peer.device_id)
            if existing and existing.alive and existing.peer.key == peer.key:
                return
            if peer.device_id in self._connecting:
                return
            self._connecting.add(peer.device_id)
            if existing:
                existing.close()
                self._conns.pop(peer.device_id, None)
        self._spawn(self._connect_loop, f"out-{peer.device_id}", peer)

    def _connect_loop(self, peer: Peer) -> None:
        delay = RECONNECT_MIN
        try:
            while not self._stop.is_set():
                conn = self._dial(peer)
                if conn is not None:
                    delay = RECONNECT_MIN
                    with self._conns_lock:
                        self._conns[peer.device_id] = conn
                    # Hand the socket over; we come back only once it dies.
                    while conn.alive and not self._stop.is_set():
                        self._stop.wait(1.0)
                    with self._conns_lock:
                        if self._conns.get(peer.device_id) is conn:
                            self._conns.pop(peer.device_id, None)

                # Only keep retrying while discovery still sees this peer.
                if self._stop.wait(delay):
                    break
                delay = min(delay * 2, RECONNECT_MAX)
                current = next(
                    (p for p in self.discovery.peers() if p.device_id == peer.device_id),
                    None,
                )
                if current is None:
                    self.log.info("%s went away; stopping reconnect", peer.name)
                    break
                # A phone that changes Wi-Fi address keeps its device id, so
                # discovery still sees it and this loop keeps running; redial
                # where it is now, not where it was. New sightings of it are
                # ignored while this loop owns the id, so nothing else would.
                if current.key != peer.key:
                    self.log.info("%s moved to %s:%d", peer.name, current.host, current.port)
                    peer = current
                    delay = RECONNECT_MIN
        finally:
            with self._conns_lock:
                self._connecting.discard(peer.device_id)

    def _dial(self, peer: Peer) -> Connection | None:
        try:
            sock = socket.create_connection((peer.host, peer.port), timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            self.log.debug("cannot reach %s: %s", peer, exc)
            return None
        sock.settimeout(30.0)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn = Connection(peer, sock)
        hello = self._build_hello_message()
        try:
            conn.send_raw(encode(hello, self.key))
        except OSError as exc:
            self.log.debug("handshake with %s failed: %s", peer, exc)
            conn.close()
            return None
        self.log.info("linked to %s", peer)
        return conn

    def _build_hello_message(self) -> Message:
        hello_header: dict = {
            "id": self.cfg.device_id,
            "name": self.cfg.device_name,
            "platform": self.discovery.platform,
            "version": __version__,
            "caps": [CAP_CHUNKED_XFER],
            "primary_device": self.cfg.primary_device or self.cfg.device_id,
        }
        # Only meaningful if we can be controlled; the other side uses it to map
        # pointer positions onto our screen.
        screen = self._local_screen_size()
        if screen is not None:
            hello_header["screen"] = [screen[0], screen[1]]
        return Message(HELLO, hello_header)

    def _broadcast_hello(self) -> None:
        """Re-send HELLO to all live peers after a screen or role change."""
        conns = self._live_connections()
        if not conns:
            return
        frame = encode(self._build_hello_message(), self.key)
        for conn in conns:
            try:
                conn.send_raw(frame)
            except (OSError, ConnectionError):
                pass

    def _static_peer_loop(self) -> None:
        """Dial peers listed in config, for networks where broadcast is blocked."""
        while not self._stop.is_set():
            for entry in self.cfg.peers:
                host, _, port_s = entry.partition(":")
                host = host.strip()
                if not host:
                    continue
                port = int(port_s) if port_s.strip().isdigit() else self.cfg.tcp_port
                known = any(
                    c.peer.host == host and c.peer.port == port
                    for c in self._live_connections()
                )
                if known:
                    continue
                pseudo_id = f"static:{host}:{port}"
                with self._conns_lock:
                    if pseudo_id in self._connecting or pseudo_id in self._conns:
                        continue
                    self._connecting.add(pseudo_id)
                peer = Peer(
                    device_id=pseudo_id,
                    name=f"{host} (configured)",
                    platform="unknown",
                    host=host,
                    port=port,
                )
                self._spawn(self._connect_static, f"static-{host}", peer)
            self._stop.wait(15.0)

    def _connect_static(self, peer: Peer) -> None:
        """Like _connect_loop but never gives up: the user asked for this peer."""
        try:
            conn = self._dial(peer)
            if conn is None:
                return
            with self._conns_lock:
                self._conns[peer.device_id] = conn
            while conn.alive and not self._stop.is_set():
                self._stop.wait(1.0)
            with self._conns_lock:
                if self._conns.get(peer.device_id) is conn:
                    self._conns.pop(peer.device_id, None)
        finally:
            with self._conns_lock:
                self._connecting.discard(peer.device_id)

    def _keepalive_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(KEEPALIVE_EVERY)
            if self._stop.is_set():
                break
            frame = encode(Message(PING, {"t": int(time.time())}), self.key)
            for conn in self._live_connections():
                try:
                    conn.send_raw(frame)
                except (OSError, ConnectionError):
                    self.log.info("lost connection to %s", conn.peer)
                    conn.close()
            self._purge_echo()

    def _live_connections(self) -> list[Connection]:
        with self._conns_lock:
            return [c for c in self._conns.values() if c.alive]

    # -- echo suppression --------------------------------------------------

    def _remember_echo(self, fingerprint: str) -> None:
        with self._echo_lock:
            self._echo[fingerprint] = time.monotonic()

    def _remember_sent(self, fingerprint: str) -> None:
        self._last_sent = fingerprint
        self._last_sent_at = time.monotonic()

    def _is_clipboard_restore(self, fingerprint: str) -> bool:
        """Record a clipboard change; True if it just put back the old contents.

        A change from P to X and straight back to P is a tool pasting X through
        the clipboard. X is what the user produced, and it has already gone out;
        sending P as well would replace it on every peer.
        """
        now = time.monotonic()
        restored = (
            fingerprint == self._clip_previous
            and fingerprint != self._clip_current
            and now - self._clip_changed_at < RESTORE_WINDOW_SECONDS
        )
        if fingerprint != self._clip_current:
            self._clip_previous = self._clip_current
            self._clip_current = fingerprint
            self._clip_changed_at = now
        return restored

    def _is_echo(self, fingerprint: str) -> bool:
        with self._echo_lock:
            return fingerprint in self._echo

    def _purge_echo(self) -> None:
        cutoff = time.monotonic() - ECHO_MEMORY_SECONDS
        with self._echo_lock:
            for fp in [k for k, v in self._echo.items() if v < cutoff]:
                del self._echo[fp]

    # -- input sharing (the software KVM) ----------------------------------

    def _ensure_injector(self) -> bool:
        """Start the local input injector if this platform supports remote control."""
        if self.injector is not None:
            return True
        try:
            from .inputshare import get_injector

            try:
                self.injector = get_injector(display_id=self.cfg.input_display)
            except TypeError:
                self.injector = get_injector()
            self.log.info("ready to be controlled from another machine")
            return True
        except Exception as exc:
            self.log.debug("not accepting remote control: %s", exc)
            return False

    def _start_input_sharing(self) -> None:
        # Being controlled is passive and cheap, so it is set up whenever the
        # platform supports it and the user has not opted out.
        if self.cfg.input_accept:
            self._ensure_injector()

        if self.cfg.input_share_enabled:
            self._start_controller()

    def _start_controller(self) -> None:
        """Start capturing input on this machine. Safe to call again later."""
        if self.controller is not None:
            return

        try:
            from .inputshare import get_controller

            kwargs = dict(
                send=self._send_input,
                edge_push=self.cfg.input_edge_push,
                corner_margin=self.cfg.input_corner_margin,
                gesture_gap=self.cfg.input_gesture_gap,
                pointer_speed=self.cfg.input_pointer_speed,
                normalise_keys=self.cfg.input_normalise_keys,
                scroll_speed=self.cfg.input_scroll_speed,
                zoom_speed=self.cfg.input_zoom_speed,
                can_cross=self._can_take_control,
                on_dictation=self.deliver_remote_dictation,
                edge=self.cfg.input_edge,
                edges_provider=self._edge_screen_map,
                on_edge_change=self._on_control_edge_change,
                display_id=self.cfg.input_display,
            )
            try:
                controller = get_controller(**kwargs)
            except TypeError:
                kwargs.pop("display_id", None)
                controller = get_controller(**kwargs)
            controller.start()
            self.controller = controller
            self.input_error = None
            # Apply anything a peer already told us while we were starting up.
            for width, height in list(self._peer_screens.values()):
                controller.set_remote_size(width, height)
        except Exception as exc:
            self.controller = None
            self.input_error = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            # Missing OS permissions or unsupported controller platform land here.
            # Never fatal: clipboard and file sharing keep working regardless.
            self.log.error("input sharing is not running.\n%s", exc)

    def _yield_controller(self) -> None:
        """Release any active remote pointer capture when yielding Primary role."""
        ctl = self.controller
        if ctl is not None and getattr(ctl, "active", False):
            try:
                ctl._enqueue(input_events.leave())
                ctl._release()
            except Exception:
                self.log.debug("could not release control", exc_info=True)
        self._active_control_edge = None

    def set_primary_device(self, target_id: str, notify_peers: bool = True) -> bool:
        """Designate which device in the workspace is Primary (this device or a peer).

        When set to this device (`""`, `"self"`, or `self.cfg.device_id`):
          - Enables local input controller so this machine drives peers.
          - Broadcasts `PRIMARY` so the previous primary yields control.
        When set to a peer's id/name:
          - Yields local controller, ensures local injector is running, re-sends
            HELLO with our screen size so the new Primary can drive us, and
            notifies peers so the chosen device promotes itself.
        """
        raw = (target_id or "").strip()
        is_self = raw in ("", "self", "__local__", "__mac__", self.cfg.device_id)
        if is_self:
            canonical = self.cfg.device_id
            self.cfg.primary_device = canonical
            self.cfg.input_share_enabled = True
            self._start_controller()
            self.log.info("this device (%s) is now Primary", self.cfg.device_name)
        else:
            canonical = raw
            for c in self._live_connections():
                if (
                    c.peer.device_id == raw
                    or c.peer.name.lower() == raw.lower()
                ):
                    canonical = c.peer.device_id
                    break
            self.cfg.primary_device = canonical
            self.cfg.input_share_enabled = False
            self._yield_controller()
            self.cfg.input_accept = True
            self._ensure_injector()
            self._broadcast_hello()
            self.log.info("primary device handed off to %s", canonical)

        if notify_peers:
            conns = self._live_connections()
            if conns:
                frame = encode(
                    Message(
                        PRIMARY,
                        {
                            "primary_id": canonical,
                            "origin": self.cfg.device_id,
                            "origin_name": self.cfg.device_name,
                        },
                    ),
                    self.key,
                )
                for conn in conns:
                    try:
                        conn.send_raw(frame)
                    except (OSError, ConnectionError):
                        pass
        self._status_dirty = True
        return True

    def _apply_remote_primary(self, msg: Message, who: str) -> None:
        """Handle a peer announcing which device is now the workspace Primary."""
        primary_id = str(msg.get("primary_id") or "").strip()
        if not primary_id:
            return
        self.log.info("%s set workspace Primary to %s", who, primary_id)
        self.set_primary_device(primary_id, notify_peers=False)

    def _remember_peer_screen(self, peer_id: str, screen, who: str) -> None:
        """Record a peer's screen size, and use it now if we can.

        Kept even without a controller: the peer may have introduced itself
        before input sharing finished starting, and re-reading it later is not
        possible because HELLO is only sent once per connection.
        """
        if screen is None:
            # HELLO without a screen: the peer does not accept control (a phone,
            # or a machine with input_accept off). Forget any size it sent before.
            removed = self._peer_screens.pop(peer_id, None)
            if removed is not None:
                self._status_dirty = True
            return
        if not isinstance(screen, (list, tuple)) or len(screen) != 2:
            return
        try:
            width, height = int(screen[0]), int(screen[1])
        except (TypeError, ValueError):
            self.log.debug("bad screen size from %s: %r", who, screen)
            return
        if width <= 0 or height <= 0:
            return
        prev = self._peer_screens.get(peer_id)
        self._peer_screens[peer_id] = (width, height)
        if self.controller is not None:
            self.controller.set_remote_size(width, height)
        if prev != (width, height):
            self._status_dirty = True

    def _local_screen_size(self) -> tuple[int, int] | None:
        """Our own screen geometry, for peers that might want to drive us."""
        if self.injector is not None:
            try:
                return self.injector.screen_size()
            except Exception:
                return None
        return None

    def _input_target(self) -> Connection | None:
        """Which peer our captured input should go to, if any will take it.

        Only a peer that advertised a screen in its HELLO can be driven: that is
        how a machine running an injector introduces itself. Phones and machines
        with input_accept off never send one, so they are never a target.
        """
        conns = [c for c in self._live_connections() if c.peer.device_id in self._peer_screens]
        preferred = (self.cfg.input_target or "").strip().lower()
        if preferred:
            for c in conns:
                if (c.peer.device_id or "").lower() == preferred or (c.peer.name or "").strip().lower() == preferred:
                    return c
        for c in conns:
            if (c.peer.platform or "").lower() == "windows":
                return c
        return conns[0] if conns else None

    def _edge_targets(self) -> dict[str, Connection]:
        """Map each configured display edge to its live controllable peer.

        Supports controlling multiple peers simultaneously on different edges
        (e.g. a Windows PC on the left edge and an Android phone on the bottom edge).
        """
        if not self.cfg.input_share_enabled:
            return {}
        conns = [c for c in self._live_connections() if c.peer.device_id in self._peer_screens]
        if not conns:
            return {}
        by_edge: dict[str, Connection] = {}
        layout = self.cfg.display_layout if isinstance(self.cfg.display_layout, dict) else {}
        for c in conns:
            entry = layout.get(c.peer.device_id)
            if isinstance(entry, dict):
                e = str(entry.get("edge", "")).strip().lower()
                if e in ("left", "right", "top", "bottom") and e not in by_edge:
                    by_edge[e] = c
        # Guarantee the primary target is always reachable on cfg.input_edge (or first free edge).
        primary = self._input_target()
        if primary is not None and primary not in by_edge.values():
            pref_edge = self.cfg.input_edge if self.cfg.input_edge in ("left", "right", "top", "bottom") else "left"
            if pref_edge not in by_edge:
                by_edge[pref_edge] = primary
            else:
                for fallback in ("right", "left", "bottom", "top"):
                    if fallback not in by_edge:
                        by_edge[fallback] = primary
                        break
        # Assign remaining controllable peers (e.g. a newly enabled Android phone without a saved layout yet).
        for c in conns:
            if c in by_edge.values():
                continue
            default_order = ("bottom", "right", "left", "top") if (c.peer.platform or "").lower() == "android" else ("left", "right", "top", "bottom")
            for fallback in default_order:
                if fallback not in by_edge:
                    by_edge[fallback] = c
                    break
        return by_edge

    def _edge_screen_map(self) -> dict[str, tuple[int, int]]:
        """Controller callback: {edge: (width, height)} for all currently armed edges."""
        out: dict[str, tuple[int, int]] = {}
        for edge, conn in self._edge_targets().items():
            size = self._peer_screens.get(conn.peer.device_id)
            if size is not None:
                out[edge] = size
        return out

    def _on_control_edge_change(self, edge: str | None) -> None:
        self._active_control_edge = edge

    def _active_input_target(self) -> Connection | None:
        """The peer currently receiving pointer/keyboard/dictation events."""
        if self._active_control_edge:
            conn = self._edge_targets().get(self._active_control_edge)
            if conn is not None:
                return conn
        return self._input_target()

    def _can_take_control(self) -> bool:
        """Controller callback: is there a machine to cross to right now?

        Also points the controller at that machine's screen size, so the entry
        position is right when more than one controllable peer has connected.
        """
        if not self.cfg.input_share_enabled:
            return False
        targets = self._edge_targets()
        if not targets:
            return False
        conn = self._active_input_target() or next(iter(targets.values()))
        size = self._peer_screens.get(conn.peer.device_id)
        if size is not None and self.controller is not None and size != self._control_size:
            self._control_size = size
            self.controller.set_remote_size(*size)
        return True

    def _send_input(self, msg: Message) -> None:
        """Controller callback. Raising makes the controller release the pointer."""
        conn = self._active_input_target()
        if conn is None:
            self._active_control_edge = None
            raise ConnectionError("no peer connected to control")
        try:
            conn.send_raw(encode(msg, self.key))
        except Exception:
            self._active_control_edge = None
            raise
        if msg.header.get("ev") == input_events.LEAVE:
            self._active_control_edge = None

    def deliver_remote_dictation(self, text: str, baseline_text: str = "") -> bool:
        """Send a locally dictated transcript to the controlled peer and paste it.

        Both the CLIP frame and the PASTE input frame are sent together in one
        locked write on the peer's outbound TCP stream, guaranteeing the remote
        clipboard holds `text` before Ctrl+V is injected.
        """
        if not text:
            return False
        conn = self._active_input_target()
        if conn is None:
            self.log.debug("dropping dictated text: no controllable peer connected")
            return False

        item = ClipItem.of_text(text)
        try:
            clip_msg = self.build_message(item)
        except TransferTooLarge as exc:
            self.log.warning(
                "not pasting dictated text: %s (limit is %s)",
                exc,
                human_bytes(self.cfg.max_payload_bytes),
            )
            return False

        fingerprint = item.fingerprint()
        # Suppress both our own clipboard watcher's echo of the transcript and
        # the dictation tool's restoration of the pre-dictation clipboard.
        if baseline_text:
            base_fp = ClipItem.of_text(baseline_text).fingerprint()
            self._remember_echo(base_fp)
            if self._clip_current != base_fp:
                self._is_clipboard_restore(base_fp)
        self._is_clipboard_restore(fingerprint)
        self._remember_echo(fingerprint)
        self._remember_sent(fingerprint)

        clip_frame = encode(clip_msg, self.key)
        paste_frame = encode(input_events.paste(), self.key)
        try:
            conn.send_raw(clip_frame + paste_frame)
        except (OSError, ConnectionError) as exc:
            self.log.info("dictation send to %s failed: %s", conn.peer, exc)
            conn.close()
            return False

        self.stats["sent"] += 1
        self.last_event = f"dictated {item.describe()}"
        self.last_transfer = {
            "direction": "sent",
            "what": item.describe(),
            "peers": 1,
            "at": time.time(),
        }
        self.log.info(
            "-> dictated %s to %s [%s]",
            item.describe(),
            conn.peer.name,
            human_bytes(len(clip_msg.body)),
        )
        return True

    def _apply_remote_input(self, msg: Message, who: str) -> None:
        if self.injector is None:
            return
        if not self.cfg.input_accept:
            return
        try:
            self.injector.handle(msg.header)
        except Exception:
            self.log.exception("could not apply input event from %s", who)

    # -- clipboard watching ------------------------------------------------

    def _kind_enabled(self, kind: str) -> bool:
        return {
            KIND_TEXT: self.cfg.sync_text,
            KIND_IMAGE: self.cfg.sync_images,
            KIND_FILES: self.cfg.sync_files,
        }.get(kind, False)

    def _watch_clipboard_loop(self) -> None:
        try:
            last_counter = self.backend.change_counter()
        except Exception:
            self.log.exception("cannot read the clipboard change counter")
            return
        try:
            item = self.backend.read()
            if item is not None and not item.is_empty():
                self._clip_current = item.fingerprint()
        except Exception as exc:
            self.log.debug("could not read the starting clipboard: %s", exc)

        while not self._stop.is_set():
            self._stop.wait(self.cfg.poll_interval)
            if self._stop.is_set():
                break
            try:
                counter = self.backend.change_counter()
            except Exception as exc:
                self.log.debug("change counter failed: %s", exc)
                continue
            if counter == last_counter:
                continue
            last_counter = counter

            try:
                item = self.backend.read()
            except Exception as exc:
                self.log.warning("could not read the clipboard: %s", exc)
                continue
            if item is None or item.is_empty():
                continue

            fingerprint = item.fingerprint()
            if self._is_clipboard_restore(fingerprint):
                self.log.debug("ignoring a clipboard restore after a paste")
                continue
            if not self._kind_enabled(item.kind):
                self.log.debug("skipping %s: that kind is disabled", item.kind)
                continue
            if self._is_echo(fingerprint):
                self.log.debug("ignoring our own clipboard write")
                continue
            # Only collapse repeats that arrive together, from one user action.
            # Blocking identical content outright means you can never copy the
            # same thing twice, which is exactly what you do with credentials.
            if (
                fingerprint == self._last_sent
                and time.monotonic() - self._last_sent_at < DUPLICATE_WINDOW_SECONDS
            ):
                continue

            if not self._live_connections():
                self.log.debug("nothing copied out: no peers connected yet")
                self._remember_sent(fingerprint)
                continue

            try:
                self.broadcast(item)
                self._remember_sent(fingerprint)
            except Exception:
                self.log.exception("failed to send clipboard contents")

    # -- sending -----------------------------------------------------------

    def build_message(self, item: ClipItem) -> Message:
        limit = self.cfg.max_payload_bytes
        header = {
            "kind": item.kind,
            "origin": self.cfg.device_id,
            "origin_name": self.cfg.device_name,
            "ts": time.time(),
        }

        if item.kind == KIND_TEXT:
            body = item.text.encode("utf-8")
            if len(body) > limit:
                raise TransferTooLarge(f"text is {human_bytes(len(body))}")
        elif item.kind == KIND_IMAGE:
            body = item.image_png
            if len(body) > limit:
                raise TransferTooLarge(f"image is {human_bytes(len(body))}")
        elif item.kind == KIND_FILES:
            body, manifest = pack(item.files, limit)
            header["files"] = manifest
            header["raw_size"] = measure(item.files)
        else:
            raise ValueError(f"cannot send kind {item.kind!r}")

        header["sha256"] = sha256(body)
        header["size"] = len(body)
        return Message(CLIP, header, body)

    def broadcast(self, item: ClipItem) -> int:
        """Send one clipboard item to every reachable peer on the local network.
        Returns how many peers it went to."""
        if self.cfg.clipboard_paused:
            self.log.debug("clipboard sharing is paused; not sending")
            return 0
        conns = self._live_connections()
        if not conns:
            return 0

        try:
            msg = self.build_message(item)
        except TransferTooLarge as exc:
            self.log.warning(
                "not sending: %s (limit is %s; raise max_payload_mb to change)",
                exc,
                human_bytes(self.cfg.max_payload_bytes),
            )
            return 0

        # Encode once: identical plaintext to every peer, so one nonce is fine.
        frame = encode(msg, self.key)

        delivered = 0
        for conn in conns:
            try:
                conn.send_raw(frame)
                delivered += 1
            except (OSError, ConnectionError) as exc:
                self.log.info("send to %s failed: %s", conn.peer, exc)
                conn.close()

        if delivered:
            self.stats["sent"] += 1
            self.last_event = f"sent {item.describe()}"
            self.last_transfer = {
                "direction": "sent", "what": item.describe(),
                "peers": delivered, "at": time.time(),
            }
            self.log.info(
                "-> %s to %d peer(s) [%s]",
                item.describe(),
                delivered,
                human_bytes(len(msg.body)),
            )
        return delivered

    def _record_peer_capabilities(self, peer_id: str, caps) -> None:
        """Record the optional protocol capability flags advertised by a peer."""
        if not peer_id:
            return
        with self._peer_caps_lock:
            self._peer_caps[peer_id] = {str(c) for c in (caps or []) if c}

    def _peer_has_capability(self, peer_id: str, cap: str) -> bool:
        if not peer_id:
            return False
        with self._peer_caps_lock:
            return cap in self._peer_caps.get(peer_id, ())

    def _send_files_chunked(
        self,
        item: ClipItem,
        conn: Connection,
        chunk_size: int = 256 * 1024,
    ) -> bool:
        """Stream a file bundle to a chunked-transfer-capable peer."""
        paths = getattr(item, "paths", None) or getattr(item, "files", None) or []
        if not paths:
            return False
        tx_id = str(uuid.uuid4())
        tmp_dir = Path(tempfile.mkdtemp(prefix="mws-xfer-"))
        archive_path = tmp_dir / "payload.zip"
        try:
            digest, manifest = pack_to_path(
                list(paths), self.cfg.max_payload_bytes, archive_path
            )
            total_bytes = archive_path.stat().st_size
            start_msg = Message(
                XFER_START,
                {
                    "tx_id": tx_id,
                    "kind": KIND_FILES,
                    "total_bytes": total_bytes,
                    "sha256": digest,
                    "manifest": manifest,
                    "origin": self.cfg.device_id,
                    "origin_name": self.cfg.device_name,
                },
            )
            conn.send_raw(encode(start_msg, self.key))
            seq = 0
            with archive_path.open("rb") as fh:
                while chunk := fh.read(chunk_size):
                    chunk_msg = Message(
                        XFER_CHUNK,
                        {"tx_id": tx_id, "seq": seq},
                        body=chunk,
                    )
                    conn.send_raw(encode(chunk_msg, self.key))
                    seq += 1
            finish_msg = Message(
                XFER_FINISH,
                {"tx_id": tx_id, "total_chunks": seq, "sha256": digest},
            )
            conn.send_raw(encode(finish_msg, self.key))
            return True
        except Exception as exc:
            self.log.debug("chunked send to %s failed: %s", conn.peer, exc)
            try:
                conn.send_raw(encode(Message(XFER_CANCEL, {"tx_id": tx_id}), self.key))
            except Exception:
                pass
            return False
        finally:
            try:
                archive_path.unlink(missing_ok=True)
                tmp_dir.rmdir()
            except OSError:
                pass

    def _broadcast_files_capaware(
        self, item: ClipItem, conns: list[Connection], legacy_msg: Message
    ) -> int:
        """Send files using chunked transfer for capable peers and legacy CLIP otherwise."""
        delivered = 0
        legacy_frame: bytes | None = None
        for conn in conns:
            peer_id = getattr(conn.peer, "device_id", "")
            if self._peer_has_capability(peer_id, CAP_CHUNKED_XFER):
                if self._send_files_chunked(item, conn):
                    delivered += 1
                    continue
            if legacy_frame is None:
                legacy_frame = encode(legacy_msg, self.key)
            try:
                conn.send_raw(legacy_frame)
                delivered += 1
            except (OSError, ConnectionError) as exc:
                self.log.info("send to %s failed: %s", conn.peer, exc)
                conn.close()
        return delivered

    # -- receiving ---------------------------------------------------------

    def _record_message_id(self, peer_id: str, msg_id: str | None) -> None:
        """Record a message ID as seen from a peer."""
        if not msg_id or not peer_id:
            return
        with self._peer_ids_lock:
            if peer_id not in self._peer_message_ids:
                self._peer_message_ids[peer_id] = {}
            self._peer_message_ids[peer_id][msg_id] = time.time()

    def _check_message_id(self, peer_id: str, msg_id: str | None) -> bool:
        """Check if a message ID is new (not seen before), for replay detection.
        
        Args:
            peer_id: Identifier of the peer
            msg_id: Unique message identifier (UUID string, or None for legacy)
        
        Returns:
            True if message is new/acceptable, False if it's a replay.
        """
        if not msg_id or not peer_id:
            return True  # No ID means accept (legacy peers)
        with self._peer_ids_lock:
            seen = self._peer_message_ids.get(peer_id, {})
            # Clean up expired IDs first, before checking for duplicates
            now = time.time()
            expired = [
                mid for mid, ts in seen.items()
                if (now - ts) > self._message_id_memory
            ]
            for mid in expired:
                del seen[mid]
            if msg_id in seen:
                return False  # Already seen, likely a replay
            return True

    def _validate_timestamp(self, msg_ts: float | int | None) -> bool:
        """Validate that a message timestamp is not excessively stale or future.
        
        Only called when timestamp metadata is present (for new messages).
        
        Args:
            msg_ts: Timestamp from message header (Unix time, seconds)
        
        Returns:
            True if timestamp is acceptable (within tolerance), False if stale/future.
        """
        if msg_ts is None:
            return True  # No timestamp; accept (legacy)
        
        now = time.time()
        # Accept if within tolerance window
        return abs(now - msg_ts) <= self._timestamp_tolerance

    def _accept_message_metadata(self, msg: Message, who: str, peer_id: str | None) -> bool:
        """Validate and accept message metadata (msg_id and timestamp).
        
        Implements the metadata acceptance logic for state-changing messages:
        - Accept legacy messages when both msg_id and msg_ts are absent
        - Reject when only one is present (incomplete metadata)
        - Validate msg_id is string and msg_ts is numeric
        - Validate freshness with _validate_timestamp
        - Check for duplicates with _check_message_id
        - Record accepted message ID
        
        Args:
            msg: The message to validate
            who: Peer description for logging
            peer_id: Peer ID for tracking
        
        Returns:
            True if message metadata is valid and accepted, False if rejected.
        """
        msg_id = msg.get("msg_id")
        msg_ts = msg.get("msg_ts")
        
        # Both present or both absent
        if msg_id is None and msg_ts is None:
            # Legacy message (no metadata): accept
            return True
        
        # One present, one missing: invalid
        if (msg_id is None) != (msg_ts is None):
            self.log.warning("incomplete message metadata from %s; dropping", who)
            return False
        
        # Both present: validate types
        if not isinstance(msg_id, str):
            self.log.warning("msg_id is not a string from %s; dropping", who)
            return False
        if not isinstance(msg_ts, (int, float)):
            self.log.warning("msg_ts is not numeric from %s; dropping", who)
            return False
        
        # Validate timestamp freshness
        if not self._validate_timestamp(msg_ts):
            self.log.warning("stale/future timestamp from %s: %s; dropping", who, msg_ts)
            return False
        
        # Check for replay
        if not self._check_message_id(peer_id or who, msg_id):
            self.log.warning("duplicate message ID from %s: %s; dropping (replay)", who, msg_id)
            return False
        
        # Record this message ID
        self._record_message_id(peer_id or who, msg_id)
        return True

    def _apply_remote_clip(self, msg: Message, who: str, peer_id: str | None = None) -> None:
        if not self.cfg.receive_enabled:
            self.log.debug("receiving is disabled; dropping payload from %s", who)
            return
        if self.cfg.clipboard_paused:
            self.log.info("clipboard sharing is paused; ignoring a payload from %s", who)
            return

        kind = msg.get("kind")
        if not self._kind_enabled(kind or ""):
            self.log.info("ignoring incoming %s from %s: that kind is disabled", kind, who)
            return

        # Validate message metadata (msg_id and timestamp)
        if not self._accept_message_metadata(msg, who, peer_id):
            return

        expected = msg.get("sha256")
        if expected and sha256(msg.body) != expected:
            self.log.warning("checksum mismatch on payload from %s; dropping", who)
            return

        try:
            if kind == KIND_TEXT:
                item = ClipItem.of_text(msg.body.decode("utf-8", "replace"))
            elif kind == KIND_IMAGE:
                item = ClipItem.of_image(msg.body)
            elif kind == KIND_FILES:
                paths = unpack(msg.body, received_dir())
                item = ClipItem.of_files(paths)
                for p in paths:
                    self.log.info("saved %s", p)
            else:
                self.log.warning("unknown clipboard kind %r from %s", kind, who)
                return
        except Exception as exc:
            self.log.error("could not decode %s payload from %s: %s", kind, who, exc)
            return

        fingerprint = item.fingerprint()
        # Register before writing: the OS notifies our own watcher immediately.
        self._remember_echo(fingerprint)
        self._remember_sent(fingerprint)

        if not self._write_clipboard(item):
            return

        self.stats["received"] += 1
        self.last_event = f"received {item.describe()}"
        self.last_transfer = {
            "direction": "received", "what": item.describe(),
            "from": msg.get("origin_name", who), "at": time.time(),
        }
        self.log.info("<- %s from %s", item.describe(), msg.get("origin_name", who))

    def _apply_chunked_xfer(self, msg: Message, who: str, peer_id: str | None = None) -> None:
        """Handle chunked transfer protocol messages.
        
        Stub for handling XFER_START, XFER_CHUNK, XFER_FINISH, XFER_CANCEL.
        Messages are gated through _accept_message_metadata before calling this.
        """
        self.log.debug("chunked transfer message from %s: %s", who, msg.type)

    def _write_clipboard(self, item: ClipItem, attempts: int = 4) -> bool:
        """Set the local clipboard, retrying while another app holds the lock."""
        for attempt in range(attempts):
            try:
                self.backend.write(item)
                return True
            except Exception as exc:
                if attempt == attempts - 1:
                    self.log.error("could not set the clipboard: %s", exc)
                    return False
                self.log.debug("clipboard write retry %d: %s", attempt + 1, exc)
                time.sleep(0.15 * (attempt + 1))
        return False

    # -- one-shot send (used by `macwinshare send`) -------------------------

    def send_once(self, item: ClipItem, wait: float = 6.0) -> int:
        """Start networking, wait for peers to appear, send once, then stop."""
        self._spawn(self._serve_loop, "server")
        self.discovery.start()
        self._spawn(self._static_peer_loop, "static-peers")

        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not self._live_connections():
            time.sleep(0.25)

        count = self.broadcast(item)
        time.sleep(0.5)  # let the last frame flush before we tear down
        self.shutdown()
        return count

    # -- menu bar ----------------------------------------------------------
    #
    # This daemon has no UI. For a menu bar app, it publishes its state to
    # status.json and takes toggles from requests.json, both in the state
    # directory.

    STATUS_EVERY = 2.0
    REQUEST_POLL_EVERY = 0.25

    def _status_loop(self) -> None:
        last_publish = 0.0
        while not self._stop.is_set():
            try:
                changed = self.apply_requests()
                now = time.monotonic()
                if changed or self._status_dirty or (now - last_publish) >= self.STATUS_EVERY:
                    self._status_dirty = False
                    self.write_status_file()
                    last_publish = now
            except Exception:
                self.log.debug("could not publish status", exc_info=True)
            self._stop.wait(self.REQUEST_POLL_EVERY)
        try:
            # Say so on the way out, so the menu does not show stale devices.
            (home_dir() / STATUS_NAME).unlink()
        except OSError:
            pass

    def _input_state(self) -> dict:
        target = self._active_input_target()
        edge_map = self._edge_targets()
        if not self.cfg.input_share_enabled:
            state = "off"
        elif self.controller is None:
            state = "unavailable"
        elif getattr(self.controller, "active", False):
            state = "controlling"
        elif not edge_map and target is None:
            state = "no_target"
        else:
            state = "ready"
        return {
            "enabled": self.cfg.input_share_enabled,
            "state": state,
            "target": target.peer.name if target is not None else None,
            "target_id": target.peer.device_id if target is not None else None,
            "preferred_target": self.cfg.input_target,
            "edge": self.cfg.input_edge,
            "active_edge": self._active_control_edge if state == "controlling" else None,
            "edges": {
                edge: {
                    "id": conn.peer.device_id,
                    "name": conn.peer.name,
                    "platform": conn.peer.platform,
                }
                for edge, conn in edge_map.items()
            },
            "pointer_speed": self.cfg.input_pointer_speed,
            "scroll_speed": self.cfg.input_scroll_speed,
            "normalise_keys": self.cfg.input_normalise_keys,
            "display": self.cfg.input_display,
            "primary_device": self.cfg.primary_device or self.cfg.device_id,
            "can_control": current_platform() in ("macos", "windows"),
            "error": self.input_error if state == "unavailable" else None,
        }

    def status_snapshot(self) -> dict:
        devices = [
            {
                "id": c.peer.device_id,
                "name": c.peer.name,
                "platform": c.peer.platform,
                "host": c.peer.host,
                "controllable": c.peer.device_id in self._peer_screens,
                "screen": list(self._peer_screens[c.peer.device_id]) if c.peer.device_id in self._peer_screens else None,
            }
            for c in self._live_connections()
        ]
        for d in devices:
            d["via"] = "lan"
        return {
            "pid": os.getpid(),
            "updated": time.time(),
            "device": self.cfg.device_name,
            "device_id": self.cfg.device_id,
            "platform": current_platform(),
            "primary_device": self.cfg.primary_device or self.cfg.device_id,
            "displays": [d.to_dict() for d in list_displays()],
            "devices": devices,
            "clipboard": {
                "paused": self.cfg.clipboard_paused,
                "send": self.cfg.send_enabled,
                "receive": self.cfg.receive_enabled,
                "text": self.cfg.sync_text,
                "images": self.cfg.sync_images,
                "files": self.cfg.sync_files,
            },
            "input": self._input_state(),
            "display_layout": self.cfg.display_layout,
            "last_transfer": self.last_transfer,
        }

    def write_status_file(self) -> Path:
        path = home_dir() / STATUS_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.status_snapshot()), encoding="utf-8")
        os.replace(tmp, path)
        return path

    def apply_requests(self) -> bool:
        """Apply toggles the menu bar asked for, then forget the request."""
        path = home_dir() / REQUESTS_NAME
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return False
        try:
            path.unlink()
        except OSError:
            pass
        try:
            req = json.loads(raw)
        except ValueError:
            self.log.warning("ignoring a malformed menu bar request")
            return False
        if not isinstance(req, dict):
            return False

        changed = False
        explicit_edge = None
        paused = req.get("clipboard_paused")
        if isinstance(paused, bool) and paused != self.cfg.clipboard_paused:
            self.cfg.clipboard_paused = paused
            self.log.info("clipboard sharing %s", "paused" if paused else "resumed")
            changed = True

        share = req.get("input_share_enabled")
        if isinstance(share, bool) and share != self.cfg.input_share_enabled:
            self.cfg.input_share_enabled = share
            changed = True
            if share:
                self.log.info("keyboard and mouse sharing switched on")
                self._start_controller()
            else:
                self.log.info("keyboard and mouse sharing switched off")
                # The tap keeps running, but the edge no longer crosses; hand
                # the pointer back if the other machine has it right now.
                ctl = self.controller
                if ctl is not None and getattr(ctl, "active", False):
                    try:
                        ctl._enqueue(input_events.leave())
                        ctl._release()
                    except Exception:
                        self.log.debug("could not release control", exc_info=True)

        for bool_key in ("send_enabled", "receive_enabled", "sync_text", "sync_images", "sync_files"):
            val = req.get(bool_key)
            if isinstance(val, bool) and val != getattr(self.cfg, bool_key):
                setattr(self.cfg, bool_key, val)
                self.log.info("%s set to %s", bool_key, val)
                changed = True

        edge = req.get("input_edge")
        if isinstance(edge, str) and edge.strip().lower() in ("left", "right", "top", "bottom"):
            norm_edge = edge.strip().lower()
            explicit_edge = norm_edge
            if norm_edge != self.cfg.input_edge:
                self.cfg.input_edge = norm_edge
                if self.controller is not None and hasattr(self.controller, "set_edge"):
                    self.controller.set_edge(norm_edge)
                self.log.info("input crossing edge set to %s", norm_edge)
                changed = True

        target_pref = req.get("input_target")
        if isinstance(target_pref, str) and target_pref.strip() != self.cfg.input_target:
            self.cfg.input_target = target_pref.strip()
            self.log.info("preferred input target set to %r", self.cfg.input_target)
            changed = True

        pspeed = req.get("input_pointer_speed")
        if isinstance(pspeed, (int, float)) and not isinstance(pspeed, bool):
            clamped = round(min(max(float(pspeed), 0.1), 10.0), 2)
            if clamped != self.cfg.input_pointer_speed:
                self.cfg.input_pointer_speed = clamped
                if self.controller is not None and hasattr(self.controller, "set_pointer_speed"):
                    self.controller.set_pointer_speed(clamped)
                changed = True

        sspeed = req.get("input_scroll_speed")
        if isinstance(sspeed, (int, float)) and not isinstance(sspeed, bool):
            clamped_s = round(min(max(float(sspeed), 0.1), 10.0), 2)
            if clamped_s != self.cfg.input_scroll_speed:
                self.cfg.input_scroll_speed = clamped_s
                if self.controller is not None and hasattr(self.controller, "set_scroll_speed"):
                    self.controller.set_scroll_speed(clamped_s)
                changed = True

        norm_keys = req.get("input_normalise_keys")
        if isinstance(norm_keys, bool) and norm_keys != self.cfg.input_normalise_keys:
            self.cfg.input_normalise_keys = norm_keys
            if self.controller is not None:
                self.controller.normalise_keys = norm_keys
            changed = True

        primary_req = req.get("primary_device")
        if isinstance(primary_req, str):
            norm_primary = primary_req.strip()
            target_id = (
                self.cfg.device_id
                if norm_primary in ("", "self", "__local__", "__mac__")
                else norm_primary
            )
            if target_id != (self.cfg.primary_device or self.cfg.device_id) or (
                target_id == self.cfg.device_id and not self.cfg.input_share_enabled
            ):
                self.set_primary_device(norm_primary, notify_peers=True)
                changed = True

        disp_req = req.get("input_display")
        if isinstance(disp_req, str) and disp_req.strip() != self.cfg.input_display:
            self.cfg.input_display = disp_req.strip()
            if self.controller is not None and hasattr(self.controller, "set_display"):
                self.controller.set_display(self.cfg.input_display)
            if self.injector is not None and hasattr(self.injector, "set_display"):
                self.injector.set_display(self.cfg.input_display)
                self._broadcast_hello()
            self.log.info("primary input display set to %r", self.cfg.input_display or "default")
            changed = True

        layout = req.get("display_layout")
        if isinstance(layout, dict):
            merged = dict(self.cfg.display_layout) if isinstance(self.cfg.display_layout, dict) else {}
            for k, v in layout.items():
                if isinstance(k, str) and isinstance(v, dict):
                    e = str(v.get("edge", "")).strip().lower()
                    if e in ("left", "right", "top", "bottom"):
                        try:
                            off = round(max(-0.65, min(0.65, float(v.get("offset", 0.0)))), 2)
                        except (TypeError, ValueError):
                            off = 0.0
                        merged[k] = {"edge": e, "offset": off}
            if merged != self.cfg.display_layout:
                self.cfg.display_layout = merged
                changed = True

        # Keep active cursor target's display_layout edge and input_edge strictly synchronized
        # so the visual arrangement and active crossing edge never drift apart.
        active_conn = self._input_target()
        active_id = (
            active_conn.peer.device_id
            if active_conn is not None
            else (self.cfg.input_target or "")
        )
        if active_id:
            cur_layout = dict(self.cfg.display_layout) if isinstance(self.cfg.display_layout, dict) else {}
            entry = cur_layout.get(active_id)
            if explicit_edge is not None:
                if not isinstance(entry, dict) or entry.get("edge") != explicit_edge:
                    off = float(entry.get("offset", 0.0)) if isinstance(entry, dict) else 0.0
                    cur_layout[active_id] = {"edge": explicit_edge, "offset": round(max(-0.65, min(0.65, off)), 2)}
                    self.cfg.display_layout = cur_layout
                    changed = True
            elif isinstance(entry, dict) and entry.get("edge") in ("left", "right", "top", "bottom"):
                layout_edge = entry["edge"]
                if layout_edge != self.cfg.input_edge:
                    self.cfg.input_edge = layout_edge
                    if self.controller is not None and hasattr(self.controller, "set_edge"):
                        self.controller.set_edge(layout_edge)
                    self.log.info("input crossing edge synced to layout: %s", layout_edge)
                    changed = True

        if changed:
            save_config(self.cfg)
            self.write_status_file()
        return changed

    # -- introspection -----------------------------------------------------

    def status(self) -> dict:
        return {
            "device": self.cfg.device_name,
            "device_id": self.cfg.device_id,
            "backend": self.backend.name,
            "peers": [str(p) for p in self.discovery.peers()],
            "connected": [str(c.peer) for c in self._live_connections()],
            "sent": self.stats["sent"],
            "received": self.stats["received"],
            "uptime": time.time() - self.stats["started"],
            "last_event": self.last_event,
            "pid": os.getpid(),
        }


def resolve_paths(raw: list[str]) -> list[Path]:
    paths = []
    for entry in raw:
        p = Path(entry).expanduser()
        if not p.exists():
            raise FileNotFoundError(entry)
        paths.append(p.resolve())
    return paths
