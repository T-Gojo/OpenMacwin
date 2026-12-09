"""SSH plumbing: find a device on the network, then run commands and scripts on it.

All connections use the fleet's own ssh_config (``ssh -F``), so the user's
~/.ssh/config can never change how the fleet connects, and each device's host
key is pinned (StrictHostKeyChecking yes).
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ..util import home_dir
from .store import (
    Device,
    Registry,
    fleet_dir,
    host_key_core,
    ssh_config_path,
    validate_host,
    validate_user,
)

# PowerShell that reads a whole script from stdin and runs it. Short enough for
# cmd.exe's 8191-character limit, whatever the script size.
PS_STDIN_BOOT = (
    "[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false);"
    "$ProgressPreference='SilentlyContinue';"
    "$r=New-Object IO.StreamReader([Console]::OpenStandardInput(),[Text.Encoding]::UTF8);"
    "$s=$r.ReadToEnd();& ([ScriptBlock]::Create($s))"
)

# Wraps a user command so its output is UTF-8 text, errors arrive on stderr as
# plain text (not CLIXML), and a failing native program's exit code comes back.
PS_WRAP = (
    "[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false);"
    "$ProgressPreference='SilentlyContinue';$global:LASTEXITCODE=0;"
    "{body};"
    "if ($LASTEXITCODE) {{ exit $LASTEXITCODE }} elseif (-not $?) {{ exit 1 }}"
)

SSH_TIMEOUT = 8


def encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def ps_command(script: str, wrap: bool = True) -> str:
    """A remote command line that runs PowerShell ``script`` (keep it short)."""
    body = PS_WRAP.format(body=script) if wrap else script
    return f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encode_ps(body)}"


def ps_boot_command() -> str:
    return ps_command(PS_STDIN_BOOT, wrap=False)


def ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


_CLIXML_S = re.compile(r'<S S="Error">(.*?)</S>', re.S)


def clean_stderr(err: str) -> str:
    """Windows PowerShell sometimes reports on stderr as CLIXML; keep only the
    error text and drop the progress records."""
    if "#< CLIXML" not in err:
        return err
    plain, _, xml = err.partition("#< CLIXML")
    msgs = []
    for m in _CLIXML_S.findall(xml):
        m = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda x: chr(int(x.group(1), 16)), m)
        m = m.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        m = m.replace("&apos;", "'").replace("&amp;", "&")
        msgs.append(m)
    return plain + "".join(msgs)


# ---------------------------------------------------------------------------
# where is the device?
# ---------------------------------------------------------------------------


def probe(host: str, port: int = 22, timeout: float = 1.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _norm_mac(m: str) -> str:
    try:
        return ":".join(f"{int(p, 16):02x}" for p in re.split(r"[:-]", m.strip()))
    except ValueError:
        return ""


def arp_table() -> dict[str, str]:
    """MAC address -> IPv4 from the kernel's ARP cache."""
    try:
        out = subprocess.run(["arp", "-an"], capture_output=True, text=True, timeout=4).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for m in re.finditer(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-fA-F:]+)", out):
        mac = _norm_mac(m.group(2))
        if mac and mac != "ff:ff:ff:ff:ff:ff":
            table[mac] = m.group(1)
    return table


def mws_status_hints(dev: Device) -> list[str]:
    """Addresses the MacWinShare daemon currently sees for this machine."""
    try:
        data = json.loads((home_dir() / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    want = (dev.hostname or "").lower()
    out = []
    for d in data.get("devices") or []:
        name = str(d.get("name", "")).lower()
        host = d.get("host")
        if want and host and name.split(" (")[0] == want:
            out.append(host)
    return out


def local_ipv4s() -> list[tuple[str, int]]:
    """(address, prefix length) for this Mac's IPv4 interfaces, primary first."""
    found: list[tuple[str, int]] = []
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=4).stdout
        for m in re.finditer(r"inet (\d+\.\d+\.\d+\.\d+) netmask 0x([0-9a-f]+)", out):
            ip, mask = m.group(1), int(m.group(2), 16)
            if ip.startswith(("127.", "169.254.")):
                continue
            found.append((ip, bin(mask).count("1")))
    except (OSError, subprocess.SubprocessError):
        pass
    primary = primary_ipv4()
    found.sort(key=lambda x: x[0] != primary)
    return found


def primary_ipv4() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def keyscan(host: str, port: int = 22, timeout: int = 3) -> str:
    """The host's ed25519 key as 'ssh-ed25519 AAAA...', or ''."""
    try:
        validate_host(host)
    except ValueError:
        return ""
    try:
        out = subprocess.run(
            ["ssh-keyscan", "-T", str(timeout), "-p", str(port), "-t", "ed25519", "--", host],
            capture_output=True, text=True, timeout=timeout + 3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in out.splitlines():
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 3:
            return f"{parts[1]} {parts[2]}"
    return ""


def scan_subnets(port: int = 22, limit_hosts: int = 1024) -> list[str]:
    """Hosts with ``port`` open on this Mac's local /24-or-smaller networks."""
    targets: list[str] = []
    for ip, prefix in local_ipv4s():
        if ip.startswith("100.") and 64 <= int(ip.split(".")[1]) < 128:
            continue  # Tailscale: not a broadcast LAN
        net = ipaddress.ip_network(f"{ip}/{max(prefix, 22)}", strict=False)
        targets += [str(h) for h in net.hosts() if str(h) != ip]
    targets = targets[:limit_hosts]
    open_hosts: list[str] = []
    with ThreadPoolExecutor(max_workers=128) as pool:
        futs = {pool.submit(probe, h, port, 0.6): h for h in targets}
        for f in as_completed(futs):
            if f.result():
                open_hosts.append(futs[f])
    return open_hosts


def candidates(dev: Device) -> list[str]:
    arp = arp_table()
    cands = [dev.host]
    cands += mws_status_hints(dev)
    cands += [arp[m] for m in (_norm_mac(x) for x in dev.macs) if m in arp]
    cands += list(dev.addresses)
    if dev.hostname:
        cands.append(f"{dev.hostname}.local")
    seen, out = set(), []
    for c in cands:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def resolve(dev: Device, reg: Registry | None = None, scan: bool = True) -> str | None:
    """Find an address where the device answers; remember it.

    Tries, in order: the last address, what the MacWinShare daemon sees, the ARP
    cache by MAC address, every address the device ever reported, its .local
    name. Failing all that, scans the LAN and accepts only a host whose host key
    matches the pinned one."""
    if dev.is_adb:
        from .android_adb import resolve_adb_target
        return resolve_adb_target(dev, reg, try_connect=scan or True)
    cands = candidates(dev)
    ok: dict[str, bool] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(cands))) as pool:
        futs = {pool.submit(probe, c, dev.port, 1.5): c for c in cands}
        for f in as_completed(futs):
            ok[futs[f]] = f.result()
    found = next((c for c in cands if ok.get(c)), None)
    if not found and scan and dev.host_key:
        want = host_key_core(dev.host_key)
        for h in scan_subnets(dev.port):
            if h in cands:
                continue
            if keyscan(h, dev.port, 2) == want:
                found = h
                break
    if found:
        changed = found != dev.host
        dev.host = found
        dev.last_seen = time.time()
        if found[0].isdigit() and found not in dev.addresses:
            dev.addresses = [found] + list(dev.addresses)[:7]
        if reg is not None and changed:
            reg.save()
    return found


# ---------------------------------------------------------------------------
# running things
# ---------------------------------------------------------------------------


class Bootstrap:
    """How to reach a machine the fleet key does not open yet: the user's own SSH
    setup (agent, keys, or a password typed once), with the host key pinned to
    the one shown to the user."""

    def __init__(self, user: str, host: str, port: int, known_hosts: str, alias: str):
        self.user, self.host, self.port = user, host, port
        self.known_hosts, self.alias = known_hosts, alias
        self.extra: list[str] = []

    def opts(self) -> list[str]:
        return list(self.extra) + [
            "-o", f"UserKnownHostsFile={self.known_hosts}", "-o", f"HostKeyAlias={self.alias}",
            "-o", "StrictHostKeyChecking=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}"]


def ssh_argv(dev: Device, host: str | None = None, *, tty: bool = False,
             batch: bool = True, extra: tuple = (), boot: Bootstrap | None = None) -> list[str]:
    if boot is not None:
        validate_user(boot.user)
        validate_host(boot.host)
        argv = ["ssh", "-tt" if tty else "-T", "-p", str(boot.port)] + boot.opts() + list(extra)
        return argv + ["--", f"{boot.user}@{boot.host}"]
    argv = ["ssh", "-E", str(fleet_dir() / "ssh.log"), "-F", str(ssh_config_path())]
    argv += ["-tt"] if tty else ["-T"]
    argv += ["-o", f"ConnectTimeout={SSH_TIMEOUT}"]
    if batch:
        argv += ["-o", "BatchMode=yes"]
    if host:
        validate_host(host)
        argv += ["-o", f"HostName={host}"]
    argv += list(extra)
    argv.append(dev.name)
    return argv


def scp_argv(dev: Device, host: str | None, boot: Bootstrap | None = None) -> tuple[list[str], str]:
    """(scp argv prefix, 'dest:' prefix) for copying to/from the device."""
    if boot is not None:
        return ["scp", "-q", "-P", str(boot.port)] + boot.opts(), f"{boot.user}@{boot.host}:"
    argv = ["scp", "-q", "-F", str(ssh_config_path()), "-o", "ControlPersist=no",
            "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}"]
    if host:
        validate_host(host)
        argv += ["-o", f"HostName={host}"]
    return argv, f"{dev.name}:"


class Result:
    def __init__(self, rc: int, out: str, err: str):
        self.rc, self.out, self.err = rc, out, err

    @property
    def ok(self) -> bool:
        return self.rc == 0

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Result(rc={self.rc}, out={self.out[:80]!r}, err={self.err[:80]!r})"


def _run(argv: list[str], stdin: str | bytes | None, timeout: float | None) -> Result:
    data = stdin.encode("utf-8") if isinstance(stdin, str) else stdin
    try:
        p = subprocess.run(
            argv, input=data, capture_output=True, timeout=timeout,
            stdin=None if data is not None else subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", "timed out")
    return Result(
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        clean_stderr(p.stderr.decode("utf-8", "replace")),
    )


def upload_text(dev: Device, host: str | None, text: str, remote_name: str,
                boot: Bootstrap | None = None, timeout: float = 60) -> Result:
    """Copy ``text`` to ``remote_name`` (relative to the remote home) with scp."""
    with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".tmp") as fh:
        fh.write(text.encode("utf-8"))
        local = fh.name
    try:
        argv, dest = scp_argv(dev, host, boot)
        return _run(argv + [local, dest + remote_name], None, timeout)
    finally:
        os.unlink(local)


PS_SCRIPT_HEAD = (
    "[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)\n"
    "$ProgressPreference='SilentlyContinue'\n"
)


def run_script(dev: Device, script: str, host: str | None = None, *,
               timeout: float | None = 120, sudo: bool = False,
               boot: Bootstrap | None = None, tty: bool = False) -> Result:
    """Run a whole script (any size) on the device and capture its output.

    Windows: the script is copied over with scp and run by PowerShell, then
    deleted (Windows OpenSSH stalls on more than 4 KB of stdin). Linux and macOS:
    piped to sh, through sudo -n when asked."""
    if dev.is_windows:
        name = f".mwsfleet-{secrets.token_hex(6)}.ps1"
        up = upload_text(dev, host, PS_SCRIPT_HEAD + script, name, boot)
        if not up.ok:
            return up
        remote = ps_command(
            f"$f=Join-Path $HOME '{name}'; try {{ & powershell.exe -NoProfile -NonInteractive "
            f"-ExecutionPolicy Bypass -File $f }} finally {{ Remove-Item -LiteralPath $f -Force "
            f"-ErrorAction SilentlyContinue }}", wrap=False)
        return _run(ssh_argv(dev, host, boot=boot, tty=tty) + [remote], None, timeout)
    if tty or sudo == "prompt":
        # sudo may ask for a password once: needs a terminal, so ship the file first
        name = f".mwsfleet-{secrets.token_hex(6)}.sh"
        up = upload_text(dev, host, script, name, boot)
        if not up.ok:
            return up
        argv = ssh_argv(dev, host, boot=boot, tty=True, batch=False) + [
            f"sudo sh ~/{name}; rc=$?; rm -f ~/{name}; exit $rc"]
        return Result(subprocess.call(argv), "", "")
    remote = "sudo -n sh -s" if sudo else "sh -s"
    return _run(ssh_argv(dev, host, boot=boot) + [remote], script, timeout)


def run_capture(dev: Device, command: str, host: str | None = None, *,
                timeout: float | None = 60, raw: bool = False,
                boot: Bootstrap | None = None) -> Result:
    """Run one command and capture its output. On Windows ``command`` is
    PowerShell unless ``raw`` (then it goes to the SSH server's default shell)."""
    remote = command if (raw or not dev.is_windows) else ps_command(command)
    return _run(ssh_argv(dev, host, boot=boot) + [remote], None, timeout)


def remote_command_line(dev: Device, command: str, *, shell: str = "auto",
                        sudo: bool = False, env: dict | None = None) -> str:
    """The command string to hand ssh for an interactive/streamed run."""
    env = env or {}
    if dev.is_windows:
        if shell == "cmd":
            pre = "".join(f"set {k}={v}&& " for k, v in env.items())
            return pre + command
        pre = "".join(f"$env:{k}={ps_quote(str(v))}; " for k, v in env.items())
        return ps_command(pre + command)
    pre = "".join(f"{k}={sh_quote(str(v))} " for k, v in env.items())
    if sudo:
        return f"sudo -n {('env ' + pre) if pre else ''}sh -c {sh_quote(command)}"
    return pre + command if pre else command


def stream(dev: Device, remote: str, host: str | None = None, *, tty: bool = False,
           prefix: str | None = None, stdin_data: bytes | None = None) -> int:
    """Run a remote command with output going straight to this terminal
    (or line-prefixed, for several devices at once)."""
    argv = ssh_argv(dev, host, tty=tty, batch=True) + [remote]
    if prefix is None and (tty or not dev.is_windows):
        if stdin_data is not None:
            return subprocess.run(argv, input=stdin_data).returncode
        return subprocess.call(argv)
    if prefix is None:
        # Windows non-TTY: stream stdout live while stripping PowerShell CLIXML progress from stderr
        p = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        err_chunks: list[bytes] = []
        def _drain_err() -> None:
            assert p.stderr is not None
            err_chunks.append(p.stderr.read())
        t = threading.Thread(target=_drain_err, daemon=True)
        t.start()
        if stdin_data is not None and p.stdin is not None:
            p.stdin.write(stdin_data)
            p.stdin.close()
        rc = p.wait()
        t.join(timeout=2)
        cleaned = clean_stderr(b"".join(err_chunks).decode("utf-8", "replace"))
        if cleaned.strip():
            sys.stderr.write(cleaned if cleaned.endswith("\n") else cleaned + "\n")
        return rc
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.DEVNULL)
    err_chunks = []
    def _drain_prefixed_err() -> None:
        assert p.stderr is not None
        err_chunks.append(p.stderr.read())
    t = threading.Thread(target=_drain_prefixed_err, daemon=True)
    t.start()
    assert p.stdout is not None
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        print(f"{prefix}{line}", flush=True)
    rc = p.wait()
    t.join(timeout=2)
    cleaned = clean_stderr(b"".join(err_chunks).decode("utf-8", "replace"))
    for line in cleaned.splitlines():
        if line.strip():
            print(f"{prefix}{line}", flush=True)
    return rc


def close_master(dev: Device, host: str | None = None) -> None:
    subprocess.run(ssh_argv(dev, host, extra=("-O", "exit")), capture_output=True, timeout=5)


def path_join_remote(dev: Device, *parts: str) -> str:
    sep = "\\" if dev.is_windows else "/"
    return sep.join(p.rstrip("/\\") for p in parts if p)


def mac_home() -> Path:
    return Path.home()
