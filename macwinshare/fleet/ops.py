"""What `mws fleet` does to devices: adopt them, set the control mode, run things
on their desktop, move files, use their GPUs, wake and forget them."""

from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from . import device_script
from .info import collect, summarize
from .sshx import (
    Bootstrap, Result, keyscan, local_ipv4s, primary_ipv4, probe, ps_command, ps_quote,
    resolve, run_capture, run_script, scan_subnets, sh_quote, ssh_argv, upload_text,
)
from .store import (
    MODES, Device, Registry, clean_name, ensure_key, host_key_core, install_ssh_include,
    key_fingerprint, key_path, mac_label, validate_host, validate_id, validate_user,
)

MWS = Path(__file__).resolve().parents[2] / "mws"
TAG = "mws-fleet-device:"
BLOCK_START = "# >>> mws-fleet (managed by the Mac; do not edit) >>>"
BLOCK_END = "# <<< mws-fleet <<<"


class FleetError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# connecting
# ---------------------------------------------------------------------------


def connect(reg: Registry, name: str, scan: bool = True) -> tuple[Device, str]:
    """The device and an address where it answers, or FleetError."""
    try:
        dev = reg.get(name)
    except KeyError as exc:
        raise FleetError(str(exc.args[0])) from None
    host = resolve(dev, reg, scan=scan)
    if not host:
        hint = f" Try: mws fleet wake {dev.name}" if dev.macs else ""
        raise FleetError(f"{dev.name} is not reachable (last seen at {dev.host or '?'}).{hint}")
    if dev.mode == "bidirectional":
        refresh_mac_address(reg, dev, host)
    return dev, host


class Probe:
    """Temporary known_hosts + Bootstrap connections for a machine not yet in the
    registry: one with the fleet key only, one with the user's own SSH setup."""

    def __init__(self, user: str, host: str, host_key: str, port: int = 22):
        self.alias = f"mwsfleet-new-{secrets.token_hex(3)}"
        fd, self.known_hosts = tempfile.mkstemp(prefix="mwsfleet-kh-")
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{self.alias} {host_key}\n")
        self.user, self.host, self.port = user, host, port

    def fleet(self) -> Bootstrap:
        b = Bootstrap(self.user, self.host, self.port, self.known_hosts, self.alias)
        b.extra = ["-F", "/dev/null", "-i", str(key_path()), "-o", "IdentitiesOnly=yes",
                   "-o", "BatchMode=yes"]
        return b

    def mine(self) -> Bootstrap:
        return Bootstrap(self.user, self.host, self.port, self.known_hosts, self.alias)

    def close(self) -> None:
        try:
            os.unlink(self.known_hosts)
        except OSError:
            pass


def _detect_os(boot: Bootstrap) -> str:
    probe_dev = Device(name="probe", id="probe", os="", user=boot.user)
    r = run_capture(probe_dev, "uname -s", boot=boot, raw=True, timeout=30)
    out = r.out.strip().lower()
    if r.ok and "darwin" in out:
        return "macos"
    if r.ok and "linux" in out:
        return "linux"
    r = run_capture(probe_dev, "cmd /c ver", boot=boot, raw=True, timeout=30)
    if "windows" in r.out.lower():
        return "windows"
    raise FleetError(f"could not tell what OS {boot.host} runs: {(r.err or r.out).strip()[:200]}")


def _facts(dev: Device, boot: Bootstrap | None = None, host: str | None = None) -> dict:
    """hostname, user, admin, addresses and the fleet marker, in one round trip."""
    if dev.is_windows:
        script = r"""
$p = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
$m = Join-Path $env:ProgramData 'MWSFleet\device.json'
[ordered]@{
  hostname = $env:COMPUTERNAME; user = $env:USERNAME
  admin = $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
  ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | ForEach-Object IPAddress)
  macs = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object Status -eq 'Up' | ForEach-Object { $_.MacAddress -replace '-', ':' })
  marker = if (Test-Path $m) { Get-Content $m -Raw | ConvertFrom-Json } else { $null }
  runner = [bool](Get-ScheduledTask -TaskPath '\MWSFleet\' -TaskName 'Session' -ErrorAction SilentlyContinue)
} | ConvertTo-Json -Compress -Depth 4
"""
        r = run_script(dev, script, host, boot=boot, timeout=60)
        line = next((ln for ln in reversed(r.out.splitlines()) if ln.startswith("{")), "")
        if not line:
            raise FleetError(f"could not read {dev.name}: {(r.err or r.out).strip()[:300]}")
        return json.loads(line)
    script = r"""
h=$(hostname 2>/dev/null | cut -d. -f1)
if sudo -n true 2>/dev/null; then a=true; else a=false; fi
if [ "$(uname -s)" = Darwin ]; then
  ips=$(ifconfig | awk '/inet / && $2 !~ /^127\./ && $2 !~ /^169\.254\./ {print $2}')
  macs=$(for i in $(ifconfig -l); do ifconfig "$i" | awk '/ether /{print $2}'; done | sort -u)
else
  ips=$(ip -o -4 addr show 2>/dev/null | awk '{split($4,a,"/"); print a[1]}' | grep -v -e '^127\.' -e '^169\.254\.')
  macs=$(for d in /sys/class/net/*; do n=${d##*/}; [ "$n" = lo ] && continue; [ "$(cat $d/operstate 2>/dev/null)" = up ] && cat $d/address; done 2>/dev/null | sort -u)
fi
echo "hostname=$h"; echo "user=$(id -un)"; echo "admin=$a"
for i in $ips; do echo "ip=$i"; done
for m in $macs; do echo "mac=$m"; done
[ -f /etc/mws-fleet/device.json ] && echo "marker=$(cat /etc/mws-fleet/device.json)"
echo "runner=true"
"""
    r = run_script(dev, script, host, boot=boot, timeout=60)
    if not r.ok and "hostname=" not in r.out:
        raise FleetError(f"could not read {dev.name}: {(r.err or r.out).strip()[:300]}")
    facts: dict = {"ips": [], "macs": []}
    for line in r.out.splitlines():
        k, _, v = line.partition("=")
        if k == "ip":
            facts["ips"].append(v)
        elif k == "mac":
            facts["macs"].append(v)
        elif k == "admin" or k == "runner":
            facts[k] = v == "true"
        elif k == "marker":
            try:
                facts["marker"] = json.loads(v)
            except ValueError:
                facts["marker"] = None
        elif k in ("hostname", "user"):
            facts[k] = v
    return facts


# ---------------------------------------------------------------------------
# installing / re-running the device setup over SSH
# ---------------------------------------------------------------------------


def enroll_doc(*, token: str, device_id: str = "auto", name: str = "auto",
               mode: str = "ask", default_mode: str = "one-way", admin: bool = True,
               keep_awake: bool = True, port: int = 0, minutes: float = 30,
               reusable: bool = False) -> dict:
    ips = [ip for ip, _ in local_ipv4s()]
    return {
        "v": 1, "token": token, "device_id": device_id or "auto", "name": name or "auto",
        "mode": mode, "default_mode": default_mode, "reusable": bool(reusable),
        "admin": bool(admin), "keep_awake": bool(keep_awake),
        "mac": {"name": mac_label(), "user": getpass.getuser(), "ips": ips,
                "mdns": local_hostname() + ".local", "port": port,
                "host_key": mac_host_key()},
        "pubkey": ensure_key(), "expires": int(time.time() + minutes * 60),
    }


def local_hostname() -> str:
    try:
        out = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                             text=True, timeout=3).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return socket.gethostname().split(".")[0]


def unix_env(doc: dict) -> str:
    """enroll.env: the enrollment as shell assignments (values are vetted)."""
    def q(v) -> str:
        return sh_quote(str(v))
    lines = {
        "MWSF_TOKEN": doc["token"], "MWSF_ID": doc["device_id"], "MWSF_NAME": doc["name"],
        "MWSF_MODE": doc["mode"], "MWSF_DEFAULT_MODE": doc.get("default_mode", "one-way"),
        "MWSF_ADMIN": "1" if doc["admin"] else "0",
        "MWSF_KEEP_AWAKE": "1" if doc["keep_awake"] else "0", "MWSF_PUBKEY": doc["pubkey"],
        "MWSF_MAC_NAME": doc["mac"]["name"], "MWSF_MAC_USER": doc["mac"].get("user", ""),
        "MWSF_MAC_IPS": " ".join(doc["mac"]["ips"]),
        "MWSF_MAC_MDNS": doc["mac"]["mdns"], "MWSF_MAC_PORT": doc["mac"]["port"],
        "MWSF_MAC_HOST_KEY": doc["mac"].get("host_key", ""),
    }
    return "".join(f"{k}={q(v)}\n" for k, v in lines.items())


def windows_preamble(doc: dict, *, quiet: bool, user: str | None = None,
                     callback: bool = True) -> str:
    js = json.dumps(doc, separators=(",", ":"))
    assert "'@" not in js
    out = f"$MWSFleetEnroll = @'\n{js}\n'@\n"
    if quiet:
        out += "$MWSFleetQuiet = $true\n"
    if user:
        out += f"$MWSFleetUser = {ps_quote(user)}\n"
    if not callback:
        out += "$MWSFleetNoCallback = $true\n"
    return out


def install_on(dev: Device, doc: dict, *, boot: Bootstrap | None = None,
               host: str | None = None, log=print) -> None:
    """Run the device setup remotely as ``dev.user`` (who must be an admin on
    Windows, or able to sudo on Linux/macOS)."""
    if dev.is_windows:
        script = windows_preamble(doc, quiet=True, user=dev.user, callback=False) + \
            device_script("setup-windows.ps1")
        r = run_script(dev, script, host, boot=boot, timeout=900)
        for line in (r.out + r.err).splitlines():
            if line.strip():
                log("    " + line.rstrip())
        if not r.ok or "Setup failed" in r.out:
            raise FleetError(f"setup on {dev.name} failed")
        return
    env = unix_env(doc) + "MWSF_NO_CALLBACK=1\nMWSF_QUIET=1\n" + f"MWSF_USER={sh_quote(dev.user)}\n"
    script = device_script("setup-unix.sh").replace("set -eu\n", "set -eu\n" + env, 1)
    r = run_script(dev, script, host, boot=boot, sudo=True, timeout=900)
    if not r.ok and ("password is required" in r.err or "a terminal is required" in r.err
                     or "sudo:" in r.err):
        log(f"  {dev.name} needs your sudo password once:")
        r = run_script(dev, script, host, boot=boot, sudo="prompt", timeout=900)
    for line in (r.out + r.err).splitlines():
        if line.strip():
            log("    " + line.rstrip())
    if not r.ok:
        raise FleetError(f"setup on {dev.name} failed (exit {r.rc})")


# ---------------------------------------------------------------------------
# adopt: bring a machine into the fleet
# ---------------------------------------------------------------------------


def adopt(reg: Registry, host: str, *, user: str | None = None, name: str | None = None,
          mode: str | None = None, port: int = 22, admin: bool = True, keep_awake: bool = False,
          hello: dict | None = None, confirm=None, log=print) -> Device:
    """Adopt the machine at ``host``.

    With ``hello`` (sent by a freshly installed device) the host key must match
    the one it reported. Otherwise the key is trusted on first use after the
    fingerprint is shown. If the fleet key does not open the machine yet, the
    user's own SSH access is used once to run the device setup."""
    try:
        host = validate_host(host)
    except ValueError as exc:
        raise FleetError(str(exc)) from None
    ensure_key()
    install_ssh_include()
    hk = keyscan(host, port=port)
    if not hk:
        raise FleetError(f"{host} does not answer SSH on port {port}")
    if hello and host_key_core(hello.get("host_key", "")) not in ("", hk):
        raise FleetError(f"{host}'s host key does not match what the installer reported; refusing")
    user = user or (hello or {}).get("user")
    if not user:
        raise FleetError("say which account to sign in as: --user NAME")
    try:
        user = validate_user(user)
    except ValueError as exc:
        raise FleetError(str(exc)) from None
    log(f"  {host}: host key {key_fingerprint(hk)}")

    pr = Probe(user, host, hk, port=port)
    try:
        fleet_boot = pr.fleet()
        os_name = (hello or {}).get("os") or _detect_os_quiet(fleet_boot) or ""
        installed = bool(os_name)
        if not installed:
            log(f"  The fleet key does not open {host} yet; using your own SSH access once.")
            if confirm and not confirm(f"Trust {host} ({key_fingerprint(hk)}) and set it up?"):
                raise FleetError("cancelled")
            os_name = _detect_os(pr.mine())
        dev = Device(name="pending", id=secrets.token_hex(6), os=os_name, user=user, host=host,
                     port=port, host_key=hk, enrolled_at=time.time())
        facts = _facts(dev, boot=fleet_boot if installed else pr.mine())
        marker = facts.get("marker") or {}
        pend = reg.pending_for_device(
            device_id=marker.get("id") or (hello or {}).get("device_id") or "",
            token=(hello or {}).get("token") or "",
            token_hash=marker.get("token_hash") or "",
        )
        settings = (pend[1] if pend else {}) or {}
        s_id = settings.get("device_id")
        raw_id = marker.get("id") or (s_id if s_id and s_id != "auto" else "") or (hello or {}).get("device_id") or dev.id
        try:
            dev.id = validate_id(str(raw_id))
        except ValueError:
            dev.id = secrets.token_hex(6)

        # Resolve control mode: if the Mac locked the enrollment to one-way or
        # bidirectional, enforce that; if enrollment mode was 'ask' (interactive
        # choice inside the package), accept what the admin installer recorded.
        s_mode = settings.get("mode", "")
        if mode:
            resolved_mode = mode
        elif s_mode in MODES:
            resolved_mode = s_mode
        else:
            cand_mode = marker.get("mode") or (hello or {}).get("mode") or settings.get("default_mode") or "one-way"
            resolved_mode = cand_mode if cand_mode in MODES else "one-way"
        if resolved_mode not in MODES:
            raise FleetError(f"mode must be one of {', '.join(MODES)}")

        s_name = settings.get("name")
        preset_name = s_name if s_name and s_name != "auto" else ""
        wanted = name or preset_name or marker.get("name") or (hello or {}).get("name") or facts.get("hostname") or host
        dev.name = clean_name(wanted)
        other = reg.devices.get(dev.name)
        if other and other.id != dev.id:
            if not name and not preset_name:
                dev.name = clean_name(f"{dev.name}-{dev.id[:4]}")
            else:
                raise FleetError(f"there is already a device called {dev.name}; pick another --name")
        existing = next((d for d in reg.devices.values() if d.id == dev.id), None)
        if existing and existing.name != dev.name:
            reg.devices.pop(existing.name, None)
        dev.hostname = facts.get("hostname", "")
        valid_ips = []
        for ip in facts.get("ips", []):
            try:
                if validate_host(ip) != host:
                    valid_ips.append(ip)
            except ValueError:
                pass
        dev.addresses = [host] + valid_ips
        dev.macs = facts.get("macs", [])
        dev.admin = bool(facts.get("admin"))

        if not installed or not marker or not facts.get("runner", True):
            doc = enroll_doc(token="adopt", device_id=dev.id, name=dev.name, mode=resolved_mode,
                             admin=admin, keep_awake=keep_awake, port=0, minutes=1)
            log(f"  Setting up {dev.name} ({os_name})...")
            install_on(dev, doc, boot=fleet_boot if installed else pr.mine(), log=log)
            facts = _facts(dev, boot=fleet_boot)  # proves the fleet key now works
            dev.admin = bool(facts.get("admin"))

        if hello and confirm:
            what = (f"{dev.name}: {hello.get('os_version') or os_name}, {dev.hostname} at {host}, "
                    f"user {user}{' (admin)' if dev.admin else ''}, control {resolved_mode}")
            if not confirm(f"Add {what}?"):
                raise FleetError("cancelled")
    finally:
        pr.close()

    dev.mode = "one-way"
    dev.last_seen = time.time()
    reg.devices[dev.name] = dev
    if pend and not settings.get("reusable"):
        reg.pending.pop(pend[0], None)
    reg.save()
    set_mode(reg, dev, resolved_mode, host=host, log=log)
    try:
        dev.summary = summarize(collect(dev, host))
        reg.save()
    except RuntimeError as exc:
        log(f"  (report not available yet: {exc})")
    return dev


def _detect_os_quiet(boot: Bootstrap) -> str:
    try:
        return _detect_os(boot)
    except FleetError:
        return ""


def setup_again(reg: Registry, dev: Device, host: str, *, keep_awake: bool = False,
                admin: bool = True, log=print) -> None:
    """Re-run the device setup (repairs the runner, firewall, key)."""
    doc = enroll_doc(token="adopt", device_id=dev.id, name=dev.name, mode=dev.mode,
                     admin=admin, keep_awake=keep_awake, port=0, minutes=1)
    install_on(dev, doc, host=host, log=log)
    facts = _facts(dev, host=host)
    dev.admin = bool(facts.get("admin"))
    dev.macs = facts.get("macs", dev.macs)
    reg.save()


# ---------------------------------------------------------------------------
# control mode
# ---------------------------------------------------------------------------


def mac_authorized_keys() -> Path:
    return Path.home() / ".ssh" / "authorized_keys"


def mac_authorize(dev: Device, pub_line: str) -> None:
    parts = pub_line.split()
    if len(parts) < 2 or not parts[0].startswith(("ssh-", "ecdsa-")):
        raise FleetError(f"{dev.name} sent an unusable key")
    line = f"{parts[0]} {parts[1]} {TAG}{dev.id} {dev.name}"
    _rewrite_authorized(lambda ln: TAG + dev.id not in ln, extra=line)


def mac_unauthorize(dev: Device) -> bool:
    return _rewrite_authorized(lambda ln: TAG + dev.id not in ln)


def _rewrite_authorized(keep, extra: str | None = None) -> bool:
    p = mac_authorized_keys()
    old = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    new = [ln for ln in old if keep(ln)]
    if extra:
        new.append(extra)
    if new == old:
        return False
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    from .store import write_private
    write_private(p, "\n".join(new) + ("\n" if new else ""))
    return True


def mac_remote_login_on() -> bool:
    return probe("127.0.0.1", 22, 1.0)


def mac_host_key() -> str:
    try:
        return host_key_core(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text())
    except OSError:
        return keyscan("127.0.0.1")


def _mac_block(mac_ip: str) -> list[str]:
    mdns = local_hostname() + ".local"
    return [
        BLOCK_START,
        f"Host mac {local_hostname().lower()}",
        f"  HostName {mac_ip or mdns}",
        f"  User {getpass.getuser()}",
        "  IdentityFile ~/.ssh/mws_fleet_ed25519",
        "  IdentitiesOnly yes",
        "  HostKeyAlias mwsfleet-mac",
        "  UserKnownHostsFile ~/.ssh/mws_fleet_known_hosts",
        "  StrictHostKeyChecking yes",
        "  ServerAliveInterval 15",
        "Host mac-mdns",
        f"  HostName {mdns}",
        f"  User {getpass.getuser()}",
        "  IdentityFile ~/.ssh/mws_fleet_ed25519",
        "  IdentitiesOnly yes",
        "  HostKeyAlias mwsfleet-mac",
        "  UserKnownHostsFile ~/.ssh/mws_fleet_known_hosts",
        "  StrictHostKeyChecking yes",
        BLOCK_END,
        "",
    ]


def _bidirectional_script(dev: Device, mac_ip: str) -> str:
    block = "\n".join(_mac_block(mac_ip))
    known = f"mwsfleet-mac {mac_host_key()}"
    mws = str(MWS)
    if dev.is_windows:
        cmd = "\r\n".join([
            "@echo off",
            "rem MacWinShare Fleet: reach the Mac. Written by the Mac; do not edit.",
            'if "%~1"=="" goto shell',
            'if /i "%~1"=="info" goto info',
            "ssh -n mac %*",
            "exit /b",
            ":shell",
            "ssh mac",
            "exit /b",
            ":info",
            f"ssh -n mac \"'{mws}' fleet local-info\"",
            "exit /b",
            "",
        ])
        return f"""
$ErrorActionPreference = 'Stop'
$utf8 = New-Object Text.UTF8Encoding($false)
$ssh = Join-Path $HOME '.ssh'
New-Item -ItemType Directory -Force -Path $ssh | Out-Null
$key = Join-Path $ssh 'mws_fleet_ed25519'
if (-not (Test-Path -LiteralPath $key)) {{ & ssh-keygen.exe -q -t ed25519 -N '""' -C '{TAG}{dev.id}' -f $key | Out-Null }}
[IO.File]::WriteAllText((Join-Path $ssh 'mws_fleet_known_hosts'), {ps_quote(known)} + "`n", $utf8)
$cfg = Join-Path $ssh 'config'
$old = if (Test-Path -LiteralPath $cfg) {{ [IO.File]::ReadAllText($cfg) }} else {{ '' }}
$old = [regex]::Replace($old, '(?s)# >>> mws-fleet.*?# <<< mws-fleet <<<\\r?\\n?', '')
[IO.File]::WriteAllText($cfg, {ps_quote(block)}.Replace("`n", "`r`n") + $old, $utf8)
$bin = Join-Path $HOME '.mws-fleet\\bin'
New-Item -ItemType Directory -Force -Path $bin | Out-Null
[IO.File]::WriteAllText((Join-Path $bin 'mac.cmd'), {ps_quote(cmd)}, $utf8)
$p = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $p) {{ $p = '' }}
if (($p -split ';') -notcontains $bin) {{ [Environment]::SetEnvironmentVariable('Path', (($p.TrimEnd(';') + ';' + $bin).TrimStart(';')), 'User') }}
'PUB ' + (Get-Content -LiteralPath ($key + '.pub') -Raw).Trim()
"""
    wrapper = "\n".join([
        "#!/bin/sh",
        "# MacWinShare Fleet: reach the Mac. Written by the Mac; do not edit.",
        'case "${1:-}" in',
        '  "") exec ssh mac ;;',
        f"  info) exec ssh mac {sh_quote(sh_quote(mws) + ' fleet local-info')} ;;",
        '  *) exec ssh mac "$@" ;;',
        "esac",
        "",
    ])
    return f"""
set -e
umask 077
mkdir -p ~/.ssh ~/.local/bin
[ -f ~/.ssh/mws_fleet_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C '{TAG}{dev.id}' -f ~/.ssh/mws_fleet_ed25519
printf '%s\\n' {sh_quote(known)} > ~/.ssh/mws_fleet_known_hosts
touch ~/.ssh/config
awk '/^# >>> mws-fleet/{{skip=1}} !skip{{print}} /^# <<< mws-fleet <<</{{skip=0}}' ~/.ssh/config > ~/.ssh/config.mwsf
{{ printf '%s\\n' {sh_quote(block)}; cat ~/.ssh/config.mwsf; }} > ~/.ssh/config
rm -f ~/.ssh/config.mwsf
printf '%s' {sh_quote(wrapper)} > ~/.local/bin/mac
chmod 755 ~/.local/bin/mac
echo "PUB $(cat ~/.ssh/mws_fleet_ed25519.pub)"
"""


def _one_way_script(dev: Device) -> str:
    if dev.is_windows:
        return r"""
$ssh = Join-Path $HOME '.ssh'
$cfg = Join-Path $ssh 'config'
if (Test-Path -LiteralPath $cfg) {
  $old = [IO.File]::ReadAllText($cfg)
  $new = [regex]::Replace($old, '(?s)# >>> mws-fleet.*?# <<< mws-fleet <<<\r?\n?', '')
  if ($new -ne $old) { [IO.File]::WriteAllText($cfg, $new, (New-Object Text.UTF8Encoding($false))) }
}
Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $ssh 'mws_fleet_ed25519'), (Join-Path $ssh 'mws_fleet_ed25519.pub'), (Join-Path $ssh 'mws_fleet_known_hosts'), (Join-Path $HOME '.mws-fleet\bin\mac.cmd')
'ONEWAY'
"""
    return r"""
if [ -f ~/.ssh/config ]; then
  awk '/^# >>> mws-fleet/{skip=1} !skip{print} /^# <<< mws-fleet <<</{skip=0}' ~/.ssh/config > ~/.ssh/config.mwsf && cat ~/.ssh/config.mwsf > ~/.ssh/config
  rm -f ~/.ssh/config.mwsf
fi
rm -f ~/.ssh/mws_fleet_ed25519 ~/.ssh/mws_fleet_ed25519.pub ~/.ssh/mws_fleet_known_hosts ~/.local/bin/mac
echo ONEWAY
"""


def set_mode(reg: Registry, dev: Device, mode: str, *, host: str | None = None, log=print) -> None:
    """one-way: only this Mac controls the device. bidirectional: the device can
    also open a shell on this Mac (`mac` / `ssh mac` there)."""
    if mode not in MODES:
        raise FleetError(f"mode must be one of {', '.join(MODES)}")
    host = host or resolve(dev, reg)
    if mode == "bidirectional":
        mac_ip = primary_ipv4()
        r = run_script(dev, _bidirectional_script(dev, mac_ip), host, timeout=60)
        pub = next((ln[4:].strip() for ln in r.out.splitlines() if ln.startswith("PUB ")), "")
        if not pub:
            raise FleetError(f"could not set up {dev.name}'s key: {(r.err or r.out).strip()[:300]}")
        mac_authorize(dev, pub)
        dev.mac_host_pushed = mac_ip
        log(f"  {dev.name} can now reach this Mac: run `mac` (or `ssh mac`) there.")
        if not mac_remote_login_on():
            log("  ! Remote Login is off on this Mac, so that will not work until you turn on\n"
                "    System Settings > General > Sharing > Remote Login.")
    else:
        removed = mac_unauthorize(dev)
        if host:
            r = run_script(dev, _one_way_script(dev), host, timeout=60)
            if "ONEWAY" not in r.out:
                log(f"  ! could not tidy {dev.name}: {(r.err or r.out).strip()[:200]}")
        log(f"  Only this Mac controls {dev.name}." + (" Its key to this Mac was removed." if removed else ""))
        dev.mac_host_pushed = ""
    dev.mode = mode
    reg.save()


def refresh_mac_address(reg: Registry, dev: Device, host: str) -> None:
    """Keep a bidirectional device's `mac` entry pointing at this Mac's address."""
    ip = primary_ipv4()
    if not ip or ip == dev.mac_host_pushed:
        return
    try:
        set_mode(reg, dev, "bidirectional", host=host, log=lambda *_: None)
    except FleetError:
        pass


# ---------------------------------------------------------------------------
# the device's desktop session
# ---------------------------------------------------------------------------


def desktop(dev: Device, host: str, command: str, *, wait: bool = True,
            timeout: float = 600) -> Result:
    """Run ``command`` in the signed-in user's desktop session (elevated on
    Windows, via the \\MWSFleet\\Session task) so windows appear on that screen
    and the session's GPU, drives and credentials are available."""
    if not dev.is_windows:
        if dev.os == "linux":
            env = ('export DISPLAY="${DISPLAY:-:0}" XDG_RUNTIME_DIR="/run/user/$(id -u)"; '
                   'export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}" '
                   'DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus"; ')
        else:
            env = ""
        if wait:
            return run_capture(dev, env + command, host, timeout=timeout)
        return run_capture(dev, f"{env}nohup sh -c {sh_quote(command)} >/dev/null 2>&1 &", host)
    jid = time.strftime("%Y%m%d%H%M%S") + secrets.token_hex(3)
    job = f"""$ErrorActionPreference = 'Continue'
$o = Join-Path $env:ProgramData 'MWSFleet\\out\\{jid}'
$code = 0
try {{
  $global:LASTEXITCODE = 0
  & {{
{command}
  }} *>&1 | Out-File -FilePath ($o + '.log') -Encoding utf8 -Width 4096
  if ($LASTEXITCODE) {{ $code = $LASTEXITCODE }}
}} catch {{ $_ | Out-File -FilePath ($o + '.log') -Append -Encoding utf8; $code = 1 }}
Set-Content -LiteralPath ($o + '.exit') -Value $code
Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
"""
    name = f".mwsfleet-job-{jid}.ps1"
    up = upload_text(dev, host, job, name)
    if not up.ok:
        return up
    submit = f"""
$root = Join-Path $env:ProgramData 'MWSFleet'
Get-ChildItem -LiteralPath (Join-Path $root 'out') -ErrorAction SilentlyContinue | Where-Object {{ $_.LastWriteTime -lt (Get-Date).AddDays(-1) }} | Remove-Item -Force -ErrorAction SilentlyContinue
$task = Get-ScheduledTask -TaskPath '\\MWSFleet\\' -TaskName 'Session' -ErrorAction SilentlyContinue
if (-not $task) {{ Remove-Item -LiteralPath (Join-Path $HOME '{name}') -Force; [Console]::Error.WriteLine('The desktop runner is missing; run: mws fleet setup {dev.name}'); exit 3 }}
$who = (Get-CimInstance Win32_ComputerSystem).UserName
$ex = @(Get-CimInstance Win32_Process -Filter "Name='explorer.exe'")
if (-not $who -and $ex.Count -eq 0) {{ Remove-Item -LiteralPath (Join-Path $HOME '{name}') -Force; [Console]::Error.WriteLine('Nobody is signed in on that PC, so there is no desktop to run on.'); exit 4 }}
Move-Item -LiteralPath (Join-Path $HOME '{name}') -Destination (Join-Path $root 'queue\\{jid}.job.ps1') -Force
Start-ScheduledTask -TaskPath '\\MWSFleet\\' -TaskName 'Session'
'QUEUED'
"""
    r = run_capture(dev, submit, host, timeout=60)
    if "QUEUED" not in r.out:
        return Result(r.rc or 1, r.out, r.err)
    if not wait:
        return Result(0, f"started on {dev.name}'s desktop (job {jid})\n", "")
    poll = f"""
$o = Join-Path $env:ProgramData 'MWSFleet\\out\\{jid}'
if (Test-Path -LiteralPath ($o + '.exit')) {{
  $log = if (Test-Path -LiteralPath ($o + '.log')) {{ [IO.File]::ReadAllText($o + '.log') }} else {{ '' }}
  $log
  '@@EXIT=' + (Get-Content -LiteralPath ($o + '.exit') -Raw).Trim()
  Remove-Item -LiteralPath ($o + '.log'), ($o + '.exit') -Force -ErrorAction SilentlyContinue
}} else {{ '@@PENDING' }}
"""
    end = time.time() + timeout
    delay = 0.4
    while time.time() < end:
        time.sleep(delay)
        delay = min(delay * 1.5, 3.0)
        r = run_capture(dev, poll, host, timeout=60)
        if "@@PENDING" in r.out:
            continue
        m = re.search(r"@@EXIT=(-?\d+)", r.out)
        if m:
            body = r.out[: m.start()].lstrip("\ufeff")
            return Result(int(m.group(1)), body, r.err)
        return Result(r.rc or 1, r.out, r.err)
    return Result(124, "", f"still running after {int(timeout)} s (job {jid})")


# ---------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------

DEFAULT_EXCLUDES = ("node_modules", ".venv", "venv", "__pycache__", ".DS_Store", ".gradle",
                    ".next", "target")


_UNSAFE_WIN_CMD = re.compile(r'["&|<>^%!\r\n\x00]')


def _check_win_tar_path(path_str: str) -> None:
    if _UNSAFE_WIN_CMD.search(path_str):
        raise FleetError(f"unsafe character in Windows remote path: {path_str!r}")


def push(dev: Device, host: str, paths: list[str], dest: str = "", *,
         include_all: bool = False) -> int:
    """Copy local files/folders into ``dest`` on the device (default: ~/MWSFleet)."""
    if dev.is_adb:
        from .android_adb import adb_push
        return adb_push(host, paths, dest=dest or "/sdcard/Download/MWSFleet")
    dest = dest or "MWSFleet"
    srcs = [Path(p).expanduser().resolve() for p in paths]
    for s in srcs:
        if not s.exists():
            raise FleetError(f"no such file: {s}")
    if dev.is_windows:
        _check_win_tar_path(dest)
        mk = run_capture(dev, f"New-Item -ItemType Directory -Force -Path {ps_quote(dest)} | Out-Null", host)
        if not mk.ok:
            raise FleetError(mk.err.strip() or "could not create the destination")
        remote = f'tar -xzf - -C "{dest}"'
    else:
        remote = f"mkdir -p {sh_quote(dest)} && tar -xzf - -C {sh_quote(dest)}"
    tar = ["tar", "-czf", "-"]
    if not include_all:
        for e in DEFAULT_EXCLUDES:
            tar += ["--exclude", e]
    for s in srcs:
        tar += ["-C", str(s.parent), s.name]
    env = dict(os.environ, COPYFILE_DISABLE="1")
    src = subprocess.Popen(tar, stdout=subprocess.PIPE, env=env)
    dst = subprocess.Popen(ssh_argv(dev, host) + [remote], stdin=src.stdout)
    assert src.stdout is not None
    src.stdout.close()
    rc = dst.wait()
    return rc or src.wait()


def pull(dev: Device, host: str, remote_paths: list[str], dest: str = ".") -> int:
    """Copy files/folders from the device into local ``dest``."""
    if dev.is_adb:
        from .android_adb import adb_pull
        return adb_pull(host, remote_paths, dest=dest)
    out = Path(dest).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    rc = 0
    for rp in remote_paths:
        if dev.is_windows:
            _check_win_tar_path(rp)
            norm = rp.replace("/", "\\").rstrip("\\")
            parent, _, leaf = norm.rpartition("\\")
            if not leaf or leaf in (".", ".."):
                raise FleetError(f"invalid remote path: {rp!r}")
            remote = f'tar -czf - -C "{parent or "."}" "{leaf}"'
        else:
            parent, _, leaf = rp.rstrip("/").rpartition("/")
            if not leaf or leaf in (".", ".."):
                raise FleetError(f"invalid remote path: {rp!r}")
            if not parent and rp.startswith("/"):
                parent = "/"
            remote = f"tar -czf - -C {sh_quote(parent or '.')} {sh_quote(leaf)}"
        src = subprocess.Popen(ssh_argv(dev, host) + [remote], stdout=subprocess.PIPE)
        dst = subprocess.Popen(
            ["tar", "-xzf", "-", "--no-same-owner", "--no-same-permissions", "-C", str(out)],
            stdin=src.stdout,
        )
        assert src.stdout is not None
        src.stdout.close()
        rc = dst.wait() or src.wait() or rc
    return rc


def read_remote_file(dev: Device, host: str, remote_path: str, *,
                     start_line: int = 1, max_lines: int = 200) -> str:
    """Read lines from a text file on the device."""
    start = max(1, int(start_line))
    count = max(1, min(2000, int(max_lines)))
    if dev.is_adb:
        from .android_adb import adb_shell
        end = start + count - 1
        r = adb_shell(host, f"sed -n '{start},{end}p' {sh_quote(remote_path)}", timeout=20)
        if not r.ok:
            raise FleetError((r.err or r.out).strip() or f"could not read {remote_path}")
        return r.out
    if dev.is_windows:
        cmd = (f"$p={ps_quote(remote_path)}; if (-not (Test-Path -LiteralPath $p)) "
               f"{{ throw \"file not found: $p\" }}; "
               f"Get-Content -LiteralPath $p -Encoding UTF8 | Select-Object -Skip {start - 1} -First {count}")
    else:
        end = start + count - 1
        cmd = f"sed -n '{start},{end}p' {sh_quote(remote_path)}"
    r = run_capture(dev, cmd, host, timeout=30)
    if not r.ok:
        raise FleetError((r.err or r.out).strip() or f"could not read {remote_path}")
    return r.out


# ---------------------------------------------------------------------------
# GPUs
# ---------------------------------------------------------------------------

GPU_QUERY = ("--query-gpu=index,name,memory.total,memory.used,utilization.gpu,temperature.gpu "
             "--format=csv,noheader,nounits")


def gpu_status(dev: Device, host: str) -> list[dict]:
    """Live NVIDIA GPU usage on one device ([] if it has none)."""
    if dev.is_adb:
        return []
    if dev.is_windows:
        cmd = ("$s=(Get-Command nvidia-smi -ErrorAction SilentlyContinue).Source; "
               "if (-not $s) { foreach ($p in @(\"$env:SystemRoot\\System32\\nvidia-smi.exe\", "
               "\"$env:ProgramFiles\\NVIDIA Corporation\\NVSMI\\nvidia-smi.exe\")) "
               "{ if (Test-Path $p) { $s=$p; break } } }; "
               f"if ($s) {{ & $s {GPU_QUERY} }}")
    else:
        cmd = f"s=$(command -v nvidia-smi || ls /usr/lib/wsl/lib/nvidia-smi 2>/dev/null); [ -n \"$s\" ] && \"$s\" {GPU_QUERY}"
    r = run_capture(dev, cmd, host, timeout=30)
    gpus = []
    for line in r.out.splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 6 or not f[0].isdigit():
            continue
        def n(v):
            try:
                return float(v)
            except ValueError:
                return None
        gpus.append({"device": dev.name, "index": int(f[0]), "name": f[1], "mem_total_mb": n(f[2]),
                     "mem_used_mb": n(f[3]), "util_pct": n(f[4]), "temp_c": n(f[5])})
    return gpus


def pick_gpu(all_gpus: list[dict]) -> dict | None:
    """The GPU with the most free memory, lightly loaded ones first."""
    def free(g):
        return (g.get("mem_total_mb") or 0) - (g.get("mem_used_mb") or 0)
    usable = sorted(all_gpus, key=lambda g: ((g.get("util_pct") or 0) > 80, -free(g)))
    return usable[0] if usable else None


def prepare_gpu_command(dev: Device, command: str, gpu_index: int | str | None = None,
                        cwd: str = "") -> str:
    """Wrap ``command`` with CUDA_VISIBLE_DEVICES, CUDA Toolkit + NVSMI PATH, and optional cwd."""
    if dev.is_windows:
        parts = []
        if gpu_index is not None:
            parts.append(f"$env:CUDA_VISIBLE_DEVICES={ps_quote(str(gpu_index))}")
        parts.append(
            "$cudaBins = @(Get-ChildItem \"$env:ProgramFiles\\NVIDIA GPU Computing Toolkit\\CUDA\\v*\\bin\" "
            "-ErrorAction SilentlyContinue | Sort-Object Name -Descending | ForEach-Object FullName); "
            "$nvsmi = \"$env:ProgramFiles\\NVIDIA Corporation\\NVSMI\"; "
            "$extra = ($cudaBins + @($nvsmi) | Where-Object { Test-Path $_ }) -join ';'; "
            "if ($extra) { $env:Path = \"$extra;$env:Path\" }"
        )
        if cwd:
            parts.append(f"Set-Location -LiteralPath {ps_quote(cwd)}")
        parts.append(command)
        return "; ".join(parts)
    parts = []
    if gpu_index is not None:
        parts.append(f"export CUDA_VISIBLE_DEVICES={sh_quote(str(gpu_index))}")
    parts.append('for d in /usr/local/cuda/bin /usr/lib/wsl/lib; do [ -d "$d" ] && PATH="$d:$PATH"; done; export PATH')
    if cwd:
        parts.append(f"cd {sh_quote(cwd)}")
    parts.append(command)
    return " && ".join(parts)


def discover(reg: Registry, *, user: str | None = None, trust_unmatched: bool = False,
             log=print) -> list[Device]:
    """Scan local subnets for machines that already installed a fleet package from
    this Mac (our fleet key opens them and their device.json matches) and adopt them."""
    ensure_key()
    known_hk = {host_key_core(d.host_key) for d in reg.devices.values() if d.host_key}
    users = []
    for u in ([user] if user else []) + [d.user for d in reg.devices.values()] + [
        getpass.getuser(), "ubuntu", "admin", "user",
    ]:
        if u and u not in users:
            users.append(u)
    hosts = scan_subnets(22)
    adopted: list[Device] = []
    for h in hosts:
        hk = keyscan(h, 22, 2)
        if not hk or hk in known_hk:
            continue
        for cand_user in users:
            pr = Probe(cand_user, h, hk)
            try:
                os_name = _detect_os_quiet(pr.fleet())
                if not os_name:
                    continue
                tmp_dev = Device(name="probe", id="probe", os=os_name, user=cand_user, host=h, host_key=hk)
                facts = _facts(tmp_dev, boot=pr.fleet())
                marker = facts.get("marker") or {}
                if not marker and not trust_unmatched:
                    continue
                pend = reg.pending_for_device(
                    device_id=marker.get("id", ""),
                    token_hash=marker.get("token_hash", ""),
                )
                if not pend and not trust_unmatched:
                    log(f"  Skipping {h} ({cand_user}): has fleet key, but token_hash is unknown "
                        f"(use `mws fleet adopt {h} --user {cand_user}` to trust manually).")
                    break
                log(f"Found fleet device at {h} ({cand_user}):")
                dev = adopt(reg, h, user=cand_user, log=log)
                adopted.append(dev)
                known_hk.add(hk)
                break
            except FleetError as exc:
                log(f"  ! {h} ({cand_user}): {exc}")
            finally:
                pr.close()
    return adopted


def run_agy(dev: Device, host: str, prompt: str, *, cwd: str = "",
            conversation: str = "", timeout: float = 900,
            extra_args: list[str] | None = None) -> Result:
    """Run headless Antigravity (`agy -p`) inside the device's signed-in session."""
    extra_args = list(extra_args or [])
    if conversation:
        extra_args += ["--conversation", conversation]
    if dev.is_windows:
        extra_ps = " ".join(ps_quote(a) for a in extra_args)
        cd_line = f"Set-Location -LiteralPath {ps_quote(cwd)}\n" if cwd else ""
        cmd = (
            f"{cd_line}"
            "$agy = Join-Path $env:LOCALAPPDATA 'agy\\bin\\agy.exe'\n"
            "if (-not (Test-Path -LiteralPath $agy)) { $agy = (Get-Command agy -ErrorAction Stop).Source }\n"
            f"$p = {ps_quote(prompt)}\n"
            f"$null | & $agy -p $p --output-format json --print-timeout {int(timeout)}s {extra_ps}"
        )
        return desktop(dev, host, cmd, wait=True, timeout=timeout + 30)
    extra_sh = " ".join(sh_quote(a) for a in extra_args)
    cd_line = f"cd {sh_quote(cwd)} && " if cwd else ""
    cmd = (
        'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"; '
        f"{cd_line}agy -p {sh_quote(prompt)} --output-format json --print-timeout {int(timeout)}s {extra_sh} </dev/null"
    )
    return run_capture(dev, cmd, host, timeout=timeout + 30)


# ---------------------------------------------------------------------------
# wake, forget
# ---------------------------------------------------------------------------


def wake(dev: Device) -> int:
    """Send a Wake-on-LAN magic packet to every MAC address the device reported."""
    sent = 0
    targets = ["255.255.255.255"]
    for ip in dev.addresses:
        if ip.count(".") == 3:
            targets.append(ip.rsplit(".", 1)[0] + ".255")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in dev.macs:
            raw = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", mac))
            if len(raw) != 6:
                continue
            pkt = b"\xff" * 6 + raw * 16
            for t in dict.fromkeys(targets):
                for port in (9, 7):
                    try:
                        s.sendto(pkt, (t, port))
                        sent += 1
                    except OSError:
                        pass
    return sent


def wipe(dev: Device, host: str, log=print) -> None:
    """Undo the device setup: the Mac's key, any reverse key, the runner, the
    firewall rule and (Linux/macOS) the sudoers rule. SSH server stays installed."""
    body = ensure_key().split()[1]
    if dev.is_windows:
        script = _one_way_script(dev) + f"""
$body = {ps_quote(body)}
foreach ($f in @((Join-Path $env:ProgramData 'ssh\\administrators_authorized_keys'), (Join-Path $HOME '.ssh\\authorized_keys'))) {{
  if (Test-Path -LiteralPath $f) {{
    $lines = @(Get-Content -LiteralPath $f | Where-Object {{ $_ -notmatch [regex]::Escape($body) }})
    [IO.File]::WriteAllText($f, (($lines -join "`r`n") + $(if ($lines.Count) {{ "`r`n" }} else {{ '' }})), (New-Object Text.UTF8Encoding($false)))
  }}
}}
Unregister-ScheduledTask -TaskPath '\\MWSFleet\\' -TaskName 'Session' -Confirm:$false -ErrorAction SilentlyContinue
Remove-NetFirewallRule -Name 'MWSFleet-SSH' -ErrorAction SilentlyContinue
Start-Process -WindowStyle Hidden -FilePath cmd.exe -ArgumentList '/c', 'timeout /t 3 >nul & rmdir /s /q "%ProgramData%\\MWSFleet"'
'WIPED'
"""
        r = run_script(dev, script, host, timeout=60)
    else:
        script = _one_way_script(dev) + f"""
f="$HOME/.ssh/authorized_keys"
[ -f "$f" ] && grep -vF {sh_quote(body)} "$f" > "$f.mwsf" && cat "$f.mwsf" > "$f"; rm -f "$f.mwsf"
sudo -n rm -f /etc/sudoers.d/mws-fleet 2>/dev/null
sudo -n rm -rf /etc/mws-fleet 2>/dev/null
echo WIPED
"""
        r = run_script(dev, script, host, timeout=60)
    if "WIPED" not in r.out:
        raise FleetError(f"could not clean {dev.name}: {(r.err or r.out).strip()[:300]}")
    log(f"  Removed the Mac's key and the fleet setup from {dev.name}.")


def forget(reg: Registry, dev: Device) -> None:
    mac_unauthorize(dev)
    reg.devices.pop(dev.name, None)
    reg.save()


def quote_args(args: list[str], windows: bool) -> str:
    """Join argv for a remote shell: PowerShell on Windows, sh elsewhere."""
    if len(args) == 1:
        return args[0]
    if windows:
        return " ".join(a if re.fullmatch(r"[\w./:=\\-]+", a) else ps_quote(a) for a in args)
    return " ".join(shlex.quote(a) for a in args)
