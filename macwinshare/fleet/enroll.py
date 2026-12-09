"""Build one-click single-file installers, portable .zip packages, and the LAN setup server.

Three frictionless ways to connect any device to this Mac (one-time Admin setup):

1. Single-file One-Click Installers (``mws fleet oneclick`` / ``mws fleet package``):
   Creates standalone, double-clickable files in ``~/MacWinShare/Fleet/`` — NO
   unzipping, NO terminal commands, NO repeated prompts:
     * ``Connect-Windows-OneWay.cmd``        (double-click -> UAC Yes -> Done!)
     * ``Connect-Windows-Bidirectional.cmd`` (double-click -> UAC Yes -> Done!)
     * ``Connect-Windows-OneClick.cmd``      (double-click -> GUI button choice -> UAC Yes -> Done!)
     * ``Connect-Mac-OneWay.command`` / ``Connect-Mac-Bidirectional.command`` / ``Connect-Mac-OneClick.command``
     * ``Connect-Linux-OneWay.sh`` / ``Connect-Linux-Bidirectional.sh`` / ``Connect-Linux-OneClick.sh``

2. 1-Click Local Browser Page (``mws fleet enroll``):
   Open ``http://<mac-ip>:45795`` on any new PC on your Wi-Fi, click ONE button
   to download & run the single-file installer, and your Mac registers it live.

3. Portable All-in-One ZIP (``MacWinShare-Fleet-Package.zip``):
   Bundles every platform in a single archive if you prefer keeping one ZIP on a USB drive.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import io
import ipaddress
import json
import os
import secrets
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import device_script
from .ops import FleetError, adopt, enroll_doc, unix_env, windows_preamble
from .sshx import probe
from .store import MODES, Device, Registry, clean_name, ensure_key, install_ssh_include, packages_dir

DEFAULT_ENROLL_PORT = 45795
ENROLL_MODES = ("ask", "one-way", "bidirectional")
MAX_BODY_BYTES = 65536
CGNAT_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def _is_private_client(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.split("%", 1)[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if addr.is_loopback or addr.is_private or addr.is_link_local:
            return True
        if isinstance(addr, ipaddress.IPv4Address) and addr in CGNAT_TAILSCALE:
            return True
    except ValueError:
        pass
    return False


# ---------------------------------------------------------------------------
# Single-file One-Click generators (NO zip / NO extraction needed)
# ---------------------------------------------------------------------------


def _with_mode(doc: dict, mode_override: str | None) -> dict:
    if not mode_override or mode_override == doc["mode"]:
        return doc
    copied = dict(doc)
    copied["mode"] = mode_override
    return copied


def oneclick_windows_cmd(doc: dict, mode_override: str | None = None) -> bytes:
    """Self-contained single-file Windows .cmd installer (double-click directly, no unzip)."""
    target_doc = _with_mode(doc, mode_override)
    header = "\r\n".join([
        "@echo off",
        "setlocal",
        "title MacWinShare Fleet - One-Click Setup",
        'set "MWSF_SELF=%~f0"',
        "powershell.exe -STA -NoProfile -ExecutionPolicy Bypass -Command "
        "\"$raw=[IO.File]::ReadAllText($env:MWSF_SELF,[Text.Encoding]::UTF8); "
        "$i=$raw.IndexOf('# === MWSFLEET_PS_START ==='); "
        "if($i -lt 0){throw 'Corrupt installer'}; Invoke-Expression $raw.Substring($i)\"",
        "exit /b %errorlevel%",
        "# === MWSFLEET_PS_START ===",
        "$MWSFleetOneClick = $true",
        "",
    ])
    ps_body = windows_preamble(target_doc, quiet=False, callback=True) + device_script("setup-windows.ps1")
    ps_crlf = ps_body.replace("\r\n", "\n").replace("\n", "\r\n")
    return (header + ps_crlf).encode("utf-8")


def oneclick_unix_script(doc: dict, mode_override: str | None = None) -> bytes:
    """Self-contained single-file macOS (.command) or Linux (.sh) installer (no unzip)."""
    target_doc = _with_mode(doc, mode_override)
    env = "MWSF_ONECLICK='1'\n" + unix_env(target_doc)
    body = device_script("setup-unix.sh").replace("set -eu\n", "set -eu\n" + env, 1)
    return body.encode("utf-8")


def oneclick_android_termux_script(doc: dict) -> bytes:
    """Self-contained Termux script to enable OpenSSH (port 8022) with this Mac's Fleet key."""
    pubkey = doc["pubkey"].strip()
    mac_name = doc["mac"]["name"]
    mac_user = doc["mac"].get("user", "")
    mac_ip = (doc["mac"].get("ips") or [doc["mac"].get("mdns", "")])[0]
    script = f"""#!/data/data/com.termux/files/usr/bin/bash
# MacWinShare Fleet — One-Click Android Termux SSH Setup (for {mac_name})
# Run once inside Termux on your Android phone:  bash Connect-Android-Termux.sh
set -e
echo "==> Installing OpenSSH in Termux..."
pkg update -y >/dev/null 2>&1 || true
pkg install -y openssh
mkdir -p ~/.ssh
chmod 700 ~/.ssh
touch ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
if ! grep -Fq {json.dumps(pubkey)} ~/.ssh/authorized_keys; then
  printf '%s\\n' {json.dumps(pubkey)} >> ~/.ssh/authorized_keys
fi
sshd || true
IP=$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{{print $2}}' | cut -d/ -f1 | head -n1)
USER_NAME=$(whoami)
echo ""
echo "Android Termux SSH is LIVE!"
echo "  Connect from {mac_name}:  ssh -p 8022 ${{USER_NAME}}@${{IP:-<phone-ip>}}"
echo "  Or enroll in Fleet:       ./mws fleet adopt ${{IP:-<phone-ip>}} --user ${{USER_NAME}} --port 8022"
echo "  (Mac reference: {mac_user}@{mac_ip})"
"""
    return script.encode("utf-8")


def _folder_guide_markdown(doc: dict) -> str:
    mac_name = doc["mac"]["name"]
    return f"""# MacWinShare Fleet — One-Click Setup Files (for {mac_name})

Copy **just one file** below to your target computer and double-click it — **no unzipping, no terminal typing, and only a single one-time Administrator approval**.

## Which file should I copy?

| Target OS | Zero-Question One-Way *(Mac → Device)* | Zero-Question Bidirectional *(Mac ↔ Device)* | GUI Button Chooser *(Pick on Screen)* |
| :--- | :--- | :--- | :--- |
| **Windows 10 / 11** | `Connect-Windows-OneWay.cmd` | `Connect-Windows-Bidirectional.cmd` | `Connect-Windows-OneClick.cmd` |
| **Another Mac** | `Connect-Mac-OneWay.command` | `Connect-Mac-Bidirectional.command` | `Connect-Mac-OneClick.command` |
| **Linux** | `Connect-Linux-OneWay.sh` | `Connect-Linux-Bidirectional.sh` | `Connect-Linux-OneClick.sh` |

> **Windows SmartScreen tip:** If Windows shows *"Windows protected your PC"* on a downloaded `.cmd` file, click **More info** → **Run anyway**, then click **Yes** on the one-time Administrator prompt.

## Even faster over Wi-Fi (no USB / file copy needed)

Run `./mws fleet enroll` on your Mac, then open **`http://<your-mac-ip>:{DEFAULT_ENROLL_PORT}`** in a browser on the new device and click the download button directly.

## Daily commands on your Mac

```bash
ssh <device>                            # direct elevated SSH shell (zero password/UAC)
./mws fleet list                        # all enrolled devices, online status, IP, hardware
./mws fleet info <device>               # live CPU, RAM, disks, network, NVIDIA GPU report
./mws fleet mode <device> one-way       # switch one-way <-> bidirectional anytime
./mws fleet run <device> "<cmd>"        # run PowerShell / shell command
./mws fleet desktop <device> "<cmd>"    # run on the signed-in desktop screen
./mws fleet push <device> ./MyProject   # fast compressed folder upload
./mws fleet pull <device> C:\\Work\\App   # fast compressed folder download
./mws fleet gpu                         # live NVIDIA GPUs across all devices
./mws fleet gpu-run "python train.py"   # run on the NVIDIA GPU with the most free VRAM
```

Full documentation: `docs/FLEET.md` in the MacWinShare repository.
"""


def write_oneclick_suite(doc: dict, dest_dir: Path | None = None) -> dict[str, Path]:
    """Write standalone single-file one-click installers into ``dest_dir``."""
    out_dir = (dest_dir or packages_dir()).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    def save(fname: str, data: bytes, executable: bool = False) -> Path:
        p = out_dir / fname
        p.write_bytes(data)
        if executable:
            try:
                os.chmod(p, 0o755)
            except OSError:
                pass
        written[fname] = p
        return p

    if doc["mode"] == "ask":
        save("Connect-Windows-OneClick.cmd", oneclick_windows_cmd(doc, "ask"))
        save("Connect-Windows-OneWay.cmd", oneclick_windows_cmd(doc, "one-way"))
        save("Connect-Windows-Bidirectional.cmd", oneclick_windows_cmd(doc, "bidirectional"))

        save("Connect-Mac-OneClick.command", oneclick_unix_script(doc, "ask"), executable=True)
        save("Connect-Mac-OneWay.command", oneclick_unix_script(doc, "one-way"), executable=True)
        save("Connect-Mac-Bidirectional.command", oneclick_unix_script(doc, "bidirectional"), executable=True)

        save("Connect-Linux-OneClick.sh", oneclick_unix_script(doc, "ask"), executable=True)
        save("Connect-Linux-OneWay.sh", oneclick_unix_script(doc, "one-way"), executable=True)
        save("Connect-Linux-Bidirectional.sh", oneclick_unix_script(doc, "bidirectional"), executable=True)
    else:
        tag = "OneWay" if doc["mode"] == "one-way" else "Bidirectional"
        save(f"Connect-Windows-{tag}.cmd", oneclick_windows_cmd(doc))
        save(f"Connect-Mac-{tag}.command", oneclick_unix_script(doc), executable=True)
        save(f"Connect-Linux-{tag}.sh", oneclick_unix_script(doc), executable=True)

    save("Connect-Android-Termux.sh", oneclick_android_termux_script(doc), executable=True)

    guide = out_dir / "HOW-TO-USE.md"
    guide.write_text(_folder_guide_markdown(doc), encoding="utf-8")
    written["HOW-TO-USE.md"] = guide
    return written


# ---------------------------------------------------------------------------
# Portable all-in-one .zip package
# ---------------------------------------------------------------------------


def _readme_text(doc: dict) -> str:
    mac_name = doc["mac"]["name"]
    mode = doc["mode"]
    if mode == "ask":
        mode_note = (
            "During setup, you can pick right on screen whether this device uses:\n"
            "  [1] One-way       - Only your Mac controls this device (default)\n"
            "  [2] Bidirectional - Your Mac and this device can control each other (`mac` / `ssh mac`)"
        )
    else:
        mode_note = f"Control mode preset by package: {mode}"

    return "\r\n".join([
        f"MacWinShare Fleet - Device Setup Package (for {mac_name})",
        "================================================================",
        "",
        "Run ONCE on each device you want to connect to your Mac.",
        "It asks for Administrator / sudo permission once so future SSH, scripts,",
        "desktop tasks, file sync, and GPU workloads never ask for permissions again.",
        "",
        mode_note,
        "",
        "HOW TO INSTALL",
        "--------------",
        "1. Unzip this entire folder first (or grab a single-file Connect-* installer",
        "   from ~/MacWinShare/Fleet/ on your Mac if you want zero unzipping!).",
        "2. Windows 10 / 11 : Double-click  Install-Windows.cmd",
        "   Another Mac     : Double-click  Install-Mac.command",
        "   Linux           : Run           sh install-linux.sh",
        "",
        "3. Back on your main Mac:",
        "     - If `mws fleet enroll` or `mws fleet oneclick --listen` is running,",
        "       the device registers automatically within seconds.",
        "     - Otherwise, run:  ./mws fleet discover",
        "",
    ])


def _zip_bytes(doc: dict) -> bytes:
    """Create the multi-platform ZIP archive in memory."""
    buf = io.BytesIO()
    prefix = "MacWinShare-Fleet"
    now_tuple = time.localtime()[:6]

    def add_file(rel_path: str, content: str | bytes, executable: bool = False) -> None:
        zi = zipfile.ZipInfo(f"{prefix}/{rel_path}", date_time=now_tuple)
        zi.compress_type = zipfile.ZIP_DEFLATED
        perm = 0o755 if executable else 0o644
        zi.external_attr = (0o100000 | perm) << 16
        raw = content.encode("utf-8") if isinstance(content, str) else content
        zf.writestr(zi, raw)

    win_json = json.dumps(doc, indent=2) + "\n"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        add_file("README.txt", _readme_text(doc))
        add_file("Install-Windows.cmd", device_script("Install-Windows.cmd"))
        add_file("Install-Mac.command", device_script("Install-Mac.command"), executable=True)
        add_file("install-linux.sh", device_script("install-linux.sh"), executable=True)
        add_file("setup-windows.ps1", device_script("setup-windows.ps1"))
        add_file("setup-unix.sh", device_script("setup-unix.sh"), executable=True)
        add_file("enroll.json", win_json)
        add_file("enroll.env", unix_env(doc))
    return buf.getvalue()


def create_enrollment(
    reg: Registry,
    *,
    name: str = "auto",
    mode: str = "ask",
    default_mode: str = "one-way",
    admin: bool = True,
    keep_awake: bool = True,
    reusable: bool = True,
    minutes: float = 525600.0,  # 365 days default for reusable packages
    port: int = DEFAULT_ENROLL_PORT,
) -> dict:
    """Mint an enrollment record, store it in ``reg.pending``, and return ``doc``."""
    if mode not in ENROLL_MODES:
        raise FleetError(f"mode must be one of {', '.join(ENROLL_MODES)}")
    if default_mode not in MODES:
        raise FleetError(f"default_mode must be one of {', '.join(MODES)}")
    ensure_key()
    install_ssh_include()
    cleaned_name = "auto" if (not name or name.strip().lower() == "auto") else clean_name(name)
    device_id = "auto" if (reusable or cleaned_name == "auto") else secrets.token_hex(6)
    token = secrets.token_urlsafe(18)
    doc = enroll_doc(
        token=token,
        device_id=device_id,
        name=cleaned_name,
        mode=mode,
        default_mode=default_mode,
        admin=admin,
        keep_awake=keep_awake,
        port=port,
        minutes=minutes,
        reusable=reusable,
    )
    reg.pending[token] = {
        "device_id": device_id,
        "name": cleaned_name,
        "mode": mode,
        "default_mode": default_mode,
        "reusable": reusable,
        "admin": admin,
        "keep_awake": keep_awake,
        "created": int(time.time()),
        "expires": doc["expires"],
    }
    reg.save()
    return doc


def build_oneclick(
    reg: Registry,
    *,
    output_dir: str | Path | None = None,
    name: str = "auto",
    mode: str = "ask",
    default_mode: str = "one-way",
    admin: bool = True,
    keep_awake: bool = True,
    reusable: bool = True,
    days: float = 365.0,
    port: int = DEFAULT_ENROLL_PORT,
) -> tuple[dict[str, Path], dict]:
    """Build standalone zero-unzip one-click installer files and return (files_map, doc)."""
    doc = create_enrollment(
        reg,
        name=name,
        mode=mode,
        default_mode=default_mode,
        admin=admin,
        keep_awake=keep_awake,
        reusable=reusable,
        minutes=days * 1440.0,
        port=port,
    )
    target_dir = Path(output_dir).expanduser().resolve() if output_dir else packages_dir()
    files = write_oneclick_suite(doc, target_dir)
    return files, doc


def build_package(
    reg: Registry,
    *,
    output: str | Path | None = None,
    name: str = "auto",
    mode: str = "ask",
    default_mode: str = "one-way",
    admin: bool = True,
    keep_awake: bool = True,
    reusable: bool = True,
    days: float = 365.0,
    port: int = DEFAULT_ENROLL_PORT,
) -> tuple[Path, dict]:
    """Write both the standalone one-click files (when using default folder) and the .zip package."""
    doc = create_enrollment(
        reg,
        name=name,
        mode=mode,
        default_mode=default_mode,
        admin=admin,
        keep_awake=keep_awake,
        reusable=reusable,
        minutes=days * 1440.0,
        port=port,
    )
    if output:
        out_path = Path(output).expanduser().resolve()
        if out_path.is_dir():
            fname = "MacWinShare-Fleet-Package.zip" if doc["name"] == "auto" else f"MacWinShare-Fleet-{doc['name']}.zip"
            out_path = out_path / fname
    else:
        fname = "MacWinShare-Fleet-Package.zip" if doc["name"] == "auto" else f"MacWinShare-Fleet-{doc['name']}.zip"
        out_path = packages_dir() / fname
        write_oneclick_suite(doc, packages_dir())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_zip_bytes(doc))
    return out_path, doc


def _win_served_script(doc: dict) -> bytes:
    body = windows_preamble(doc, quiet=False, callback=True) + device_script("setup-windows.ps1")
    return body.encode("utf-8")


def _unix_served_script(doc: dict) -> bytes:
    env = unix_env(doc)
    body = device_script("setup-unix.sh").replace("set -eu\n", "set -eu\n" + env, 1)
    return body.encode("utf-8")


def one_liners(doc: dict, host: str, port: int) -> dict[str, str]:
    """Return SHA-256-pinned one-line install commands and browser URLs."""
    d = dict(doc, mac=dict(doc["mac"], port=port))
    tok = d["token"]
    base = f"http://{host}:{port}/f/{tok}"
    win_bytes = _win_served_script(d)
    unix_bytes = _unix_served_script(d)
    win_hash = hashlib.sha256(win_bytes).hexdigest().upper()
    unix_hash = hashlib.sha256(unix_bytes).hexdigest()

    win_cmd = (
        f"$u='{base}/win.ps1'; $b=(Invoke-WebRequest -UseBasicParsing $u).Content; "
        f"if ($b -is [byte[]]) {{ $s=[Text.Encoding]::UTF8.GetString($b) }} else {{ $s=[string]$b }}; "
        f"$h=(Get-FileHash -InputStream ([IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($s))) "
        f"-Algorithm SHA256).Hash; if ($h -ne '{win_hash}') {{ throw \"SHA256 mismatch: $h\" }}; "
        f"Invoke-Expression $s"
    )
    unix_cmd = (
        f"curl -fsSL '{base}/unix.sh' -o /tmp/mwsf.sh && "
        f"(printf '%s  /tmp/mwsf.sh\\n' '{unix_hash}' | sha256sum -c - >/dev/null 2>&1 || "
        f"printf '%s  /tmp/mwsf.sh\\n' '{unix_hash}' | shasum -a 256 -c - >/dev/null) && "
        f"sudo sh /tmp/mwsf.sh; rm -f /tmp/mwsf.sh"
    )
    return {
        "short_url": f"http://{host}:{port}/",
        "browser_url": f"{base}/",
        "zip_url": f"{base}/package.zip",
        "windows_ps": win_cmd,
        "unix_sh": unix_cmd,
        "windows_sha256": win_hash,
        "unix_sha256": unix_hash,
    }


def _landing_html(doc: dict, cmds: dict[str, str]) -> bytes:
    mac_name = html.escape(doc["mac"]["name"])
    tok = html.escape(doc["token"])
    mode = doc["mode"]
    win_cmd = html.escape(cmds["windows_ps"])
    unix_cmd = html.escape(cmds["unix_sh"])
    zip_url = html.escape(cmds["zip_url"])

    if mode == "ask":
        win_buttons = (
            f'<a class="btn primary" href="/f/{tok}/Connect-Windows-OneWay.cmd">Windows 1-Click: One-Way (Mac &rarr; PC)</a> '
            f'<a class="btn bi" href="/f/{tok}/Connect-Windows-Bidirectional.cmd">Windows 1-Click: Bidirectional (Mac &harr; PC)</a> '
            f'<a class="btn ghost" href="/f/{tok}/Connect-Windows-OneClick.cmd">Windows GUI Chooser (.cmd)</a>'
        )
        unix_buttons = (
            f'<a class="btn primary" href="/f/{tok}/Connect-Mac-OneClick.command">macOS 1-Click (.command)</a> '
            f'<a class="btn ghost" href="/f/{tok}/Connect-Linux-OneWay.sh">Linux 1-Click One-Way (.sh)</a> '
            f'<a class="btn ghost" href="/f/{tok}/Connect-Linux-Bidirectional.sh">Linux 1-Click Bidirectional (.sh)</a>'
        )
    else:
        label = "One-Way" if mode == "one-way" else "Bidirectional"
        tag = "OneWay" if mode == "one-way" else "Bidirectional"
        win_buttons = f'<a class="btn primary" href="/f/{tok}/Connect-Windows-{tag}.cmd">Download Windows 1-Click Setup ({label})</a>'
        unix_buttons = (
            f'<a class="btn primary" href="/f/{tok}/Connect-Mac-{tag}.command">macOS 1-Click ({label})</a> '
            f'<a class="btn ghost" href="/f/{tok}/Connect-Linux-{tag}.sh">Linux 1-Click ({label})</a>'
        )

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>One-Click Connect to {mac_name}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 820px; margin: 32px auto; padding: 0 20px; background: #111318; color: #eceef4; line-height: 1.5; }}
  h1 {{ font-size: 1.6rem; margin-bottom: 0.2rem; }}
  .sub {{ color: #9aa3b2; margin-bottom: 1.4rem; }}
  .card {{ background: #1a1d24; border: 1px solid #2b303c; border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }}
  .btns {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; }}
  .btn {{ display: inline-block; color: #fff; text-decoration: none; font-weight: 600; padding: 11px 16px; border-radius: 8px; font-size: 0.94rem; }}
  .btn.primary {{ background: #5e5ce6; }}
  .btn.bi {{ background: #1f885b; }}
  .btn.ghost {{ background: #2a2f3b; border: 1px solid #3c4354; }}
  .hint {{ color: #9aa3b2; font-size: 0.86rem; margin-top: 10px; }}
  pre {{ background: #0d0f13; border: 1px solid #262b36; border-radius: 8px; padding: 12px; overflow-x: auto; font-size: 0.83rem; color: #c8d3f5; white-space: pre-wrap; word-break: break-all; }}
  code {{ color: #a6da95; }}
</style>
</head>
<body>
  <h1>One-Click Connect to {mac_name}</h1>
  <div class="sub">Single-file download &middot; No unzipping &middot; One-time Administrator approval</div>

  <div class="card">
    <strong>Windows 10 / 11 &mdash; Click &amp; Open (No Unzip Needed)</strong>
    <div class="btns">{win_buttons}</div>
    <div class="hint">Click a button above, open the downloaded <code>.cmd</code> file, and click <strong>Yes</strong> once on the Windows Administrator prompt. (If SmartScreen appears, click <em>More info &rarr; Run anyway</em>.)</div>
  </div>

  <div class="card">
    <strong>Another Mac or Linux &mdash; Single-File Setup</strong>
    <div class="btns">{unix_buttons}</div>
    <div class="hint">Or download the all-in-one archive: <a style="color:#8ea0ff" href="{zip_url}">MacWinShare-Fleet-Package.zip</a></div>
  </div>

  <div class="card">
    <strong>Terminal One-Liners (SHA-256 Verified)</strong>
    <p style="margin:6px 0 4px;font-size:0.9rem;color:#9aa3b2">Windows Administrator PowerShell:</p>
    <pre>{win_cmd}</pre>
    <p style="margin:10px 0 4px;font-size:0.9rem;color:#9aa3b2">Linux or macOS Terminal:</p>
    <pre>{unix_cmd}</pre>
  </div>
</body>
</html>
"""
    return page.encode("utf-8")


class EnrollmentServer:
    """Thread-safe LAN HTTP server serving 1-click single-file installers & /hello callbacks."""

    def __init__(self, reg: Registry, primary_doc: dict, *, port: int = DEFAULT_ENROLL_PORT,
                 confirm=None, log=print):
        self.reg = reg
        self.primary_doc = primary_doc
        self.confirm = confirm
        self.log = log
        self.lock = threading.Lock()
        self.enrolled: list[Device] = []
        self.event = threading.Event()
        self._httpd = self._bind(port)
        self.port = self._httpd.server_address[1]
        self.primary_doc["mac"]["port"] = self.port
        self._thread: threading.Thread | None = None

    def _bind(self, preferred_port: int) -> ThreadingHTTPServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def _match_doc(self) -> tuple[str, dict, str] | None:
                raw_path = self.path.split("?", 1)[0].strip("/")
                if raw_path == "":
                    with outer.lock:
                        return outer.primary_doc["token"], dict(outer.primary_doc), ""
                parts = raw_path.split("/")
                if len(parts) < 2 or parts[0] != "f":
                    return None
                req_tok = parts[1]
                action = parts[2] if len(parts) > 2 else ""
                with outer.lock:
                    if hmac.compare_digest(req_tok, outer.primary_doc["token"]):
                        return req_tok, dict(outer.primary_doc), action
                    pend = outer.reg.pending_for_device(token=req_tok)
                    if not pend:
                        return None
                    tok, meta = pend
                    if float(meta.get("expires", 0)) <= time.time():
                        return None
                    doc = enroll_doc(
                        token=tok,
                        device_id=meta.get("device_id", "auto"),
                        name=meta.get("name", "auto"),
                        mode=meta.get("mode", "ask"),
                        default_mode=meta.get("default_mode", "one-way"),
                        admin=meta.get("admin", True),
                        keep_awake=meta.get("keep_awake", True),
                        port=outer.port,
                        minutes=max(1.0, (float(meta["expires"]) - time.time()) / 60.0),
                        reusable=meta.get("reusable", True),
                    )
                    return tok, doc, action

            def _send(self, code: int, ctype: str, body: bytes, extra_headers: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _resolve_oneclick_mode(self, doc: dict, requested: str) -> str | None:
                # Enforce package mode lock: a 'one-way' locked enrollment never serves 'bidirectional'
                if doc["mode"] in MODES and requested != doc["mode"]:
                    return None
                return requested

            def do_GET(self) -> None:
                if not _is_private_client(self.client_address[0]):
                    self._send(403, "text/plain; charset=utf-8", b"LAN / Tailscale clients only\n")
                    return
                matched = self._match_doc()
                if not matched:
                    self._send(404, "text/plain; charset=utf-8", b"not found\n")
                    return
                _, doc, action = matched
                doc["mac"] = dict(doc["mac"], port=outer.port)
                host_hdr = (self.headers.get("Host") or "").split(":")[0]
                host_ip = host_hdr or (doc["mac"]["ips"][0] if doc["mac"]["ips"] else doc["mac"]["mdns"])

                oneclick_map = {
                    "Connect-Windows-OneClick.cmd": ("win", "ask"),
                    "Connect-Windows-OneWay.cmd": ("win", "one-way"),
                    "Connect-Windows-Bidirectional.cmd": ("win", "bidirectional"),
                    "Connect-Mac-OneClick.command": ("unix", "ask"),
                    "Connect-Mac-OneWay.command": ("unix", "one-way"),
                    "Connect-Mac-Bidirectional.command": ("unix", "bidirectional"),
                    "Connect-Linux-OneClick.sh": ("unix", "ask"),
                    "Connect-Linux-OneWay.sh": ("unix", "one-way"),
                    "Connect-Linux-Bidirectional.sh": ("unix", "bidirectional"),
                }

                if action in oneclick_map:
                    family, req_mode = oneclick_map[action]
                    eff_mode = self._resolve_oneclick_mode(doc, req_mode)
                    if eff_mode is None:
                        self._send(403, "text/plain; charset=utf-8", b"mode not allowed by enrollment\n")
                        return
                    payload = oneclick_windows_cmd(doc, eff_mode) if family == "win" else oneclick_unix_script(doc, eff_mode)
                    self._send(
                        200,
                        "application/octet-stream",
                        payload,
                        {"Content-Disposition": f'attachment; filename="{action}"'},
                    )
                elif action == "win.ps1":
                    self._send(200, "text/plain; charset=utf-8", _win_served_script(doc))
                elif action == "unix.sh":
                    self._send(200, "text/x-shellscript; charset=utf-8", _unix_served_script(doc))
                elif action == "package.zip":
                    fname = "MacWinShare-Fleet-Package.zip" if doc["name"] == "auto" else f"MacWinShare-Fleet-{doc['name']}.zip"
                    self._send(
                        200,
                        "application/zip",
                        _zip_bytes(doc),
                        {"Content-Disposition": f'attachment; filename="{fname}"'},
                    )
                elif action == "":
                    cmds = one_liners(doc, host_ip, outer.port)
                    self._send(200, "text/html; charset=utf-8", _landing_html(doc, cmds))
                else:
                    self._send(404, "text/plain; charset=utf-8", b"not found\n")

            def do_POST(self) -> None:
                if not _is_private_client(self.client_address[0]):
                    self._send(403, "application/json", b'{"ok":false,"error":"forbidden"}\n')
                    return
                matched = self._match_doc()
                if not matched or matched[2] != "hello":
                    self._send(404, "application/json", b'{"ok":false,"error":"not found"}\n')
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                if length <= 0 or length > MAX_BODY_BYTES:
                    self._send(400, "application/json", b'{"ok":false,"error":"bad body size"}\n')
                    return
                try:
                    hello = json.loads(self.rfile.read(length).decode("utf-8"))
                except ValueError:
                    self._send(400, "application/json", b'{"ok":false,"error":"invalid json"}\n')
                    return
                peer_ip = self.client_address[0]
                cands = [peer_ip] + [ip for ip in (hello.get("ips") or []) if ip != peer_ip]
                target_ip = next((ip for ip in cands if ip and probe(ip, 22, 2.0)), peer_ip)
                try:
                    with outer.lock:
                        outer.log(f"\n==> Incoming device callback from {hello.get('hostname') or target_ip} ({target_ip})...")
                        dev = adopt(
                            outer.reg,
                            target_ip,
                            user=hello.get("user"),
                            hello=hello,
                            confirm=outer.confirm,
                            log=outer.log,
                        )
                        outer.enrolled.append(dev)
                        outer.log(f"==> Registered '{dev.name}' ({dev.os}, {dev.mode}) at {dev.host}!")
                        outer.event.set()
                    body = json.dumps({"ok": True, "name": dev.name, "mode": dev.mode}).encode("utf-8")
                    self._send(200, "application/json", body)
                except FleetError as exc:
                    outer.log(f"  ! Could not finish adopting {target_ip}: {exc}")
                    body = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                    self._send(500, "application/json", body)

        for p in ([preferred_port, 0] if preferred_port else [0]):
            try:
                return ThreadingHTTPServer(("0.0.0.0", p), Handler)
            except OSError:
                continue
        raise FleetError("could not bind an HTTP listener port")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=3)
