"""Fleet state on the Mac: the device registry, this Mac's fleet key, pinned host
keys and the generated SSH config.

Everything lives in ``~/.macwinshare/fleet`` (``$MACWINSHARE_HOME/fleet``):

    id_ed25519, id_ed25519.pub   the key every device trusts (no passphrase, so
                                 nothing ever prompts)
    known_hosts                  each device's host key, pinned at enrollment
    devices.json                 the registry (mode 0600)
    ssh_config                   one Host block per device; ~/.ssh/config
                                 includes it, so plain `ssh <name>` works too
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..util import home_dir

MODES = ("one-way", "bidirectional")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")
USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._\\$-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
INCLUDE_MARK = "# MacWinShare Fleet (mws fleet): devices by name"


def validate_host(host: str) -> str:
    h = (host or "").strip()
    if not h or not HOST_RE.match(h):
        raise ValueError(f"invalid host address: {host!r}")
    return h


def validate_user(user: str) -> str:
    u = (user or "").strip()
    if not u or not USER_RE.match(u):
        raise ValueError(f"invalid username: {user!r}")
    return u


def validate_id(device_id: str) -> str:
    d = (device_id or "").strip()
    if not d or not ID_RE.match(d):
        raise ValueError(f"invalid device id: {device_id!r}")
    return d


def fleet_dir() -> Path:
    d = home_dir() / "fleet"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def key_path() -> Path:
    return fleet_dir() / "id_ed25519"


def known_hosts_path() -> Path:
    return fleet_dir() / "known_hosts"


def ssh_config_path() -> Path:
    return fleet_dir() / "ssh_config"


def registry_path() -> Path:
    return fleet_dir() / "devices.json"


def packages_dir() -> Path:
    d = Path.home() / "MacWinShare" / "Fleet"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean_name(name: str) -> str:
    """A device name usable as an SSH host alias and a file name."""
    n = re.sub(r"[^a-z0-9._-]+", "-", name.strip().lower()).strip("-.")
    n = n[:40]
    if not n or not NAME_RE.match(n):
        raise ValueError(f"not a usable device name: {name!r}")
    return n


def write_private(path: Path, text: str) -> None:
    """Atomically write a file only this user can read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class Device:
    name: str
    id: str
    os: str  # windows | linux | macos | android
    user: str
    host: str = ""  # last address that answered
    hostname: str = ""
    addresses: list = field(default_factory=list)
    macs: list = field(default_factory=list)
    port: int = 22
    mode: str = "one-way"
    admin: bool = False
    host_key: str = ""  # "ssh-ed25519 AAAA..."
    transport: str = "ssh"  # ssh | adb
    adb_serial: str = ""
    enrolled_at: float = 0.0
    last_seen: float = 0.0
    mac_host_pushed: str = ""  # Mac address written into the device's ssh config
    summary: dict = field(default_factory=dict)

    @property
    def alias(self) -> str:
        """HostKeyAlias: survives renames and address changes."""
        return f"mwsfleet-{self.id}"

    @property
    def is_windows(self) -> bool:
        return self.os == "windows"

    @property
    def is_android(self) -> bool:
        return self.os == "android"

    @property
    def is_adb(self) -> bool:
        return self.transport == "adb"

    @classmethod
    def from_dict(cls, d: dict) -> "Device":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


class Registry:
    """devices.json: enrolled devices plus pending enrollments."""

    def __init__(self, devices: dict | None = None, pending: dict | None = None):
        self.devices: dict[str, Device] = devices or {}
        self.pending: dict[str, dict] = pending or {}

    # -- persistence -------------------------------------------------------------

    @classmethod
    def load(cls) -> "Registry":
        p = registry_path()
        if not p.exists():
            return cls()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        devices = {
            n: Device.from_dict(d) for n, d in (data.get("devices") or {}).items()
        }
        now = time.time()
        pending = {
            t: e
            for t, e in (data.get("pending") or {}).items()
            if float(e.get("expires", 0)) > now
        }
        return cls(devices, pending)

    def save(self) -> None:
        data = {
            "version": 1,
            "devices": {n: asdict(d) for n, d in sorted(self.devices.items())},
            "pending": self.pending,
        }
        write_private(registry_path(), json.dumps(data, indent=2) + "\n")
        write_known_hosts(self)
        write_ssh_config(self)

    # -- lookups -----------------------------------------------------------------

    def get(self, name: str) -> Device:
        key = name.strip().lower()
        if key in self.devices:
            return self.devices[key]
        matches = [d for d in self.devices.values() if d.hostname.lower() == key or d.id == key]
        if len(matches) == 1:
            return matches[0]
        names = ", ".join(sorted(self.devices)) or "none yet"
        raise KeyError(f"no device called {name!r} (enrolled: {names})")

    def pending_for_device(self, device_id: str = "", token: str = "",
                           token_hash: str = "") -> tuple[str, dict] | None:
        if token:
            for t, e in self.pending.items():
                if hmac.compare_digest(t, token):
                    return t, e
        if token_hash:
            for t, e in self.pending.items():
                th = hashlib.sha256(t.encode("utf-8")).hexdigest()
                if hmac.compare_digest(th, token_hash):
                    return t, e
        if device_id and device_id != "auto":
            for t, e in self.pending.items():
                if e.get("device_id") == device_id:
                    return t, e
        return None


# ---------------------------------------------------------------------------
# keys, known_hosts, ssh_config
# ---------------------------------------------------------------------------


def mac_label() -> str:
    try:
        out = subprocess.run(
            ["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=3
        ).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return socket.gethostname().split(".")[0]


def ensure_key() -> str:
    """Create the fleet key on first use; return the public key line."""
    k = key_path()
    if not k.exists():
        comment = "mws-fleet@" + re.sub(r"[^A-Za-z0-9._-]+", "-", mac_label())
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(k)],
            check=True,
        )
    return Path(str(k) + ".pub").read_text(encoding="utf-8").strip()


def key_fingerprint(pub_line: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".pub", delete=False) as fh:
        fh.write(pub_line.strip() + "\n")
        tmp = fh.name
    try:
        out = subprocess.run(
            ["ssh-keygen", "-lf", tmp], capture_output=True, text=True, timeout=5
        ).stdout.split()
        return out[1] if len(out) > 1 else "?"
    finally:
        os.unlink(tmp)


def host_key_core(line: str) -> str:
    """'ssh-ed25519 AAAA... comment' -> 'ssh-ed25519 AAAA...'."""
    parts = line.split()
    return " ".join(parts[:2]) if len(parts) >= 2 else ""


def write_known_hosts(reg: Registry) -> None:
    lines = [
        f"{d.alias} {host_key_core(d.host_key)}"
        for d in reg.devices.values()
        if host_key_core(d.host_key)
    ]
    write_private(known_hosts_path(), "\n".join(lines) + ("\n" if lines else ""))


def _q(path: Path) -> str:
    s = str(path)
    return f'"{s}"' if " " in s else s


def write_ssh_config(reg: Registry) -> None:
    fd = fleet_dir()
    out = [
        "# Generated by MacWinShare Fleet; rewritten on every change. Do not edit.",
        "# Each device by name: ssh <name>, scp <name>:path, VS Code Remote-SSH <name>.",
        "",
    ]
    for d in sorted(reg.devices.values(), key=lambda x: x.name):
        if d.is_adb:
            continue
        target_host = d.host or (d.addresses[0] if d.addresses else d.hostname)
        validate_host(target_host)
        validate_user(d.user)
        validate_id(d.id)
        out += [
            f"Host {d.name} mwsfleet-{d.name}",
            f"  HostName {target_host}",
            f"  User {d.user}",
            f"  Port {d.port}",
            f"  IdentityFile {_q(key_path())}",
            "  IdentitiesOnly yes",
            "  ForwardAgent no",
            f"  HostKeyAlias {d.alias}",
            f"  UserKnownHostsFile {_q(known_hosts_path())}",
            "  StrictHostKeyChecking yes",
            "  ServerAliveInterval 15",
            "  ServerAliveCountMax 4",
            "  ControlMaster auto",
            f"  ControlPath {_q(fd / 'cm-%C')}",
            "  ControlPersist 10m",
            "",
        ]
    write_private(ssh_config_path(), "\n".join(out))


def install_ssh_include() -> bool:
    """Put `Include <fleet ssh_config>` at the top of ~/.ssh/config, once.

    Returns True if the file was changed."""
    cfg = Path.home() / ".ssh" / "config"
    line = f"Include {_q(ssh_config_path())}"
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    if line in text:
        return False
    cfg.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = f"{INCLUDE_MARK}\n{line}\n\n{text}"
    write_private(cfg, new)
    return True
