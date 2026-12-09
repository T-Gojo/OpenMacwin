"""LAN peer discovery over UDP broadcast.

Each device shouts a small announcement every few seconds. The announcement is
sealed with the pairing key, so devices that are not paired with us are simply
undecryptable noise and get ignored.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import dataclass, field
from ipaddress import ip_address, ip_network
from typing import Callable

from .crypto import DecryptError, open_sealed, seal
from .util import logger

BEACON_MAGIC = b"MWSD"
ANNOUNCE_EVERY = 3.0
PEER_TIMEOUT = 20.0


@dataclass
class Peer:
    device_id: str
    name: str
    platform: str
    host: str
    port: int
    last_seen: float = field(default_factory=time.monotonic)
    # Empty for clipboard nodes. "continuity" is an old Continuity app, which
    # never takes clipboard payloads; such peers are ignored.
    role: str = ""

    @property
    def key(self) -> tuple[str, int]:
        return (self.host, self.port)

    def __str__(self) -> str:
        return f"{self.name} [{self.host}:{self.port}]"


def _local_addresses() -> list[str]:
    """Best-effort list of our own IPv4 addresses, used to skip our own beacons."""
    addrs = {"127.0.0.1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    # The routable address is often not in the hostname lookup; ask the kernel.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            addrs.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(addrs)


def host_allowed(host: str, allow_networks: list[str]) -> bool:
    if not allow_networks:
        return True
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    for cidr in allow_networks:
        try:
            if addr in ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


class Discovery:
    """Announces us and reports peers as they appear."""

    def __init__(
        self,
        *,
        device_id: str,
        device_name: str,
        platform: str,
        tcp_port: int,
        udp_port: int,
        key: bytes,
        allow_networks: list[str] | None = None,
        on_peer: Callable[[Peer], None] | None = None,
    ) -> None:
        self.device_id = device_id
        self.device_name = device_name
        self.platform = platform
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.key = key
        self.allow_networks = allow_networks or []
        self.on_peer = on_peer

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._peers: dict[str, Peer] = {}
        self._own_addrs = set(_local_addresses())

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        for target in (self._listen_loop, self._announce_loop):
            t = threading.Thread(target=target, name=target.__name__, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()

    # -- peer table --------------------------------------------------------

    def peers(self) -> list[Peer]:
        cutoff = time.monotonic() - PEER_TIMEOUT
        with self._lock:
            return [p for p in self._peers.values() if p.last_seen >= cutoff]

    def _record(self, peer: Peer) -> bool:
        """Returns True if this is a peer we had not seen recently."""
        with self._lock:
            existing = self._peers.get(peer.device_id)
            # A peer that went quiet past the timeout and came back counts as
            # fresh even on the same address: its connect loop has since given
            # up, so somebody has to start a new one.
            fresh = (
                existing is None
                or existing.key != peer.key
                or (peer.last_seen - existing.last_seen) > PEER_TIMEOUT
            )
            if existing and not fresh:
                existing.last_seen = peer.last_seen
                existing.name = peer.name
            else:
                self._peers[peer.device_id] = peer
        return fresh

    # -- threads -----------------------------------------------------------

    def _beacon(self) -> bytes:
        payload = json.dumps(
            {
                "id": self.device_id,
                "name": self.device_name,
                "platform": self.platform,
                "port": self.tcp_port,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return BEACON_MAGIC + seal(self.key, payload, aad=BEACON_MAGIC)

    def _announce_loop(self) -> None:
        log = logger()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            while not self._stop.is_set():
                packet = self._beacon()
                for target in ("255.255.255.255", "<broadcast>"):
                    try:
                        sock.sendto(packet, (target, self.udp_port))
                        break
                    except OSError as exc:
                        log.debug("broadcast to %s failed: %s", target, exc)
                self._stop.wait(ANNOUNCE_EVERY)
        finally:
            sock.close()

    def _listen_loop(self) -> None:
        log = logger()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        try:
            sock.bind(("", self.udp_port))
        except OSError as exc:
            log.error("cannot bind UDP %d for discovery: %s", self.udp_port, exc)
            sock.close()
            return
        sock.settimeout(1.0)

        try:
            while not self._stop.is_set():
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop.is_set():
                        break
                    continue

                peer = self._parse(data, addr[0])
                if peer is None:
                    continue
                if self._record(peer) and self.on_peer:
                    log.info("discovered %s", peer)
                    try:
                        self.on_peer(peer)
                    except Exception:
                        log.exception("peer callback failed")
        finally:
            sock.close()

    def _parse(self, data: bytes, host: str) -> Peer | None:
        if not data.startswith(BEACON_MAGIC):
            return None
        if host in self._own_addrs:
            return None
        if not host_allowed(host, self.allow_networks):
            return None
        try:
            payload = open_sealed(self.key, data[len(BEACON_MAGIC) :], aad=BEACON_MAGIC)
            info = json.loads(payload.decode("utf-8"))
        except (DecryptError, ValueError, UnicodeDecodeError):
            return None  # not one of ours

        device_id = info.get("id")
        if not device_id or device_id == self.device_id:
            return None
        return Peer(
            device_id=device_id,
            name=info.get("name") or host,
            platform=info.get("platform") or "unknown",
            host=host,
            port=int(info.get("port") or self.tcp_port),
            role=str(info.get("role") or ""),
        )
