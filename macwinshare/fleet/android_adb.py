"""Android phone terminal, Wi-Fi ADB, telemetry, and Termux SSH support for Fleet."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from .sshx import Result, probe, sh_quote
from .store import Device, Registry, clean_name

ANDROID_REMOTE_CONTROL_COMPONENT = (
    "io.github.tgojo.openmacwin/com.macwinshare.service.RemoteControlService"
)


def find_adb() -> str:
    """Locate the `adb` binary on macOS / Linux."""
    found = shutil.which("adb")
    if found:
        return found
    for cand in (
        Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / "adb",
        Path("/opt/homebrew/bin/adb"),
        Path("/usr/local/bin/adb"),
        Path("/usr/bin/adb"),
    ):
        if cand.exists() and os.access(cand, os.X_OK):
            return str(cand)
    return ""


def list_adb_devices(include_offline: bool = False) -> list[dict]:
    """Return attached USB and wireless ADB devices from `adb devices -l`."""
    adb = find_adb()
    if not adb:
        return []
    try:
        out = subprocess.run(
            [adb, "devices", "-l"], capture_output=True, text=True, timeout=6
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows: list[dict] = []
    for line in out.splitlines()[1:]:
        s = line.strip()
        if not s or s.startswith("*"):
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if not include_offline and state != "device":
            continue
        meta: dict[str, str] = {}
        for tok in parts[2:]:
            if ":" in tok:
                k, _, v = tok.partition(":")
                meta[k] = v
        is_wifi = (":" in serial) or ("_adb-tls-connect" in serial)
        rows.append(
            {
                "serial": serial,
                "state": state,
                "model": (meta.get("model") or "").replace("_", " "),
                "device": meta.get("device") or "",
                "transport": "wifi" if is_wifi else "usb",
            }
        )
    return rows


def adb_shell(target: str, cmd: str, timeout: float = 30.0) -> Result:
    """Run a shell command on an Android device via `adb -s <target> shell`."""
    adb = find_adb()
    if not adb:
        return Result(127, "", "adb not found (install Android Platform Tools: brew install android-platform-tools)")
    try:
        p = subprocess.run(
            [adb, "-s", target, "shell", cmd],
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", "adb shell timed out")
    except OSError as exc:
        return Result(127, "", str(exc))
    return Result(
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        p.stderr.decode("utf-8", "replace"),
    )


def resolve_adb_target(dev: Device, reg: Registry | None = None, *, try_connect: bool = True) -> str | None:
    """Find an active ADB target (USB serial, wireless TLS serial, or IP:5555) for `dev`."""
    adb = find_adb()
    if not adb:
        return None
    live = list_adb_devices()
    live_serials = {d["serial"]: d for d in live}

    # 1. Exact saved ADB serial (USB or TLS wireless)
    if dev.adb_serial and dev.adb_serial in live_serials:
        return dev.adb_serial

    # 2. Active IP:port wireless ADB
    wifi_target = f"{dev.host}:{dev.port or 5555}" if dev.host else ""
    if wifi_target and wifi_target in live_serials:
        return wifi_target

    # 3. Any online device whose model or serial substring matches
    want_model = (dev.hostname or "").strip().lower()
    want_serial = (dev.adb_serial or "").strip().lower()
    for row in live:
        s_low = row["serial"].lower()
        m_low = (row.get("model") or "").lower()
        if want_serial and want_serial in s_low:
            return row["serial"]
        if want_model and m_low and (want_model == m_low or want_model in m_low):
            return row["serial"]

    # 4. Try reconnecting over Wi-Fi ADB (IP:5555) if port is open
    if try_connect and dev.host:
        port = dev.port or 5555
        if probe(dev.host, port, 1.0):
            try:
                p = subprocess.run(
                    [adb, "connect", f"{dev.host}:{port}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if "connected" in (p.stdout + p.stderr).lower():
                    dev.last_seen = time.time()
                    if reg is not None:
                        reg.save()
                    return f"{dev.host}:{port}"
            except (OSError, subprocess.SubprocessError):
                pass
    return None


def phone_wifi_ip(target: str) -> str:
    """Read the Android phone's primary Wi-Fi IPv4 address."""
    r = adb_shell(
        target,
        "ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1",
        timeout=8,
    )
    ip = r.out.strip().splitlines()[0].strip() if r.out.strip() else ""
    if ip and re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
        return ip
    r2 = adb_shell(
        target,
        "ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i==\"src\") print $(i+1)}' | head -n1",
        timeout=8,
    )
    ip2 = r2.out.strip().splitlines()[0].strip() if r2.out.strip() else ""
    return ip2 if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip2) else ""


def enable_wifi_adb(serial: str, port: int = 5555) -> tuple[str | None, str]:
    """Switch a USB-connected phone to wireless TCP ADB on `port` and connect to it."""
    adb = find_adb()
    if not adb:
        return None, ""
    ip = phone_wifi_ip(serial)
    if ("_adb-tls-connect" in serial) or (":" in serial and re.match(r"^\d+\.\d+\.\d+\.\d+:\d+$", serial)):
        return serial, ip or serial.split(":", 1)[0]
    try:
        subprocess.run([adb, "-s", serial, "tcpip", str(port)], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return None, ip
    if not ip:
        return None, ""
    time.sleep(1.2)
    target = f"{ip}:{port}"
    try:
        p = subprocess.run([adb, "connect", target], capture_output=True, text=True, timeout=8)
        if "connected" in (p.stdout + p.stderr).lower():
            return target, ip
    except (OSError, subprocess.SubprocessError):
        pass
    return None, ip


def enable_remote_cursor_service(target: str) -> bool:
    """Enable MacWin Share's opt-in RemoteControlService AccessibilityService via ADB."""
    cur = adb_shell(target, "settings get secure enabled_accessibility_services", timeout=8).out.strip()
    services = [s.strip() for s in cur.split(":") if s.strip() and s.strip().lower() != "null"]
    if ANDROID_REMOTE_CONTROL_COMPONENT not in services:
        services.append(ANDROID_REMOTE_CONTROL_COMPONENT)
    joined = ":".join(services)
    r1 = adb_shell(
        target,
        f"settings put secure enabled_accessibility_services {sh_quote(joined)}",
        timeout=8,
    )
    r2 = adb_shell(target, "settings put secure accessibility_enabled 1", timeout=8)
    return r1.ok and r2.ok


def collect_android_report(dev: Device, target: str | None = None) -> dict:
    """Collect live Android hardware, battery, RAM, storage, GPU, screen, and SSH info."""
    tgt = target or resolve_adb_target(dev, try_connect=True)
    if not tgt:
        raise RuntimeError(f"{dev.name}: Android device is offline on ADB")

    script = (
        "echo model=$(getprop ro.product.model);"
        "echo manufacturer=$(getprop ro.product.manufacturer);"
        "echo android=$(getprop ro.build.version.release);"
        "echo sdk=$(getprop ro.build.version.sdk);"
        "echo abi=$(getprop ro.product.cpu.abi);"
        "echo soc=$(getprop ro.soc.model);"
        "echo hw=$(getprop ro.hardware);"
        "echo cores=$(nproc 2>/dev/null || echo 8);"
        "echo uptime=$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 0);"
        "echo memtotal=$(awk '/MemTotal:/{print $2}' /proc/meminfo 2>/dev/null);"
        "echo memavail=$(awk '/MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null);"
        "echo disk=$(df -k /data 2>/dev/null | tail -n1);"
        "echo screen=$(wm size 2>/dev/null | tail -n1);"
        "echo bat_lvl=$(dumpsys battery 2>/dev/null | awk '/level:/{print $2; exit}');"
        "echo bat_ac=$(dumpsys battery 2>/dev/null | awk '/AC powered:|USB powered:|Wireless powered:/{if($3==\"true\") p=1} END{print p+0}');"
        "echo gpu=$(dumpsys SurfaceFlinger 2>/dev/null | grep -m1 'GLES:' || true);"
        "echo ip=$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1);"
        "echo serial=$(getprop ro.serialno);"
        "echo rc_on=$(settings get secure enabled_accessibility_services 2>/dev/null);"
    )
    res = adb_shell(tgt, script, timeout=20)
    if not res.ok and not res.out.strip():
        raise RuntimeError(f"{dev.name}: adb shell failed: {res.err.strip() or res.rc}")

    kv: dict[str, str] = {}
    for line in res.out.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            kv[k.strip()] = v.strip()

    model = kv.get("model") or dev.hostname or dev.name
    manufacturer = kv.get("manufacturer") or ""
    android_ver = kv.get("android") or "?"
    sdk = kv.get("sdk") or ""
    soc = kv.get("soc") or kv.get("hw") or kv.get("abi") or "ARM64"
    cores = int(kv["cores"]) if kv.get("cores", "").isdigit() else None
    uptime_s = int(kv["uptime"]) if kv.get("uptime", "").isdigit() else None

    mem_total_kb = int(kv["memtotal"]) if kv.get("memtotal", "").isdigit() else 0
    mem_avail_kb = int(kv["memavail"]) if kv.get("memavail", "").isdigit() else 0
    mem_total_mb = round(mem_total_kb / 1024) if mem_total_kb else None
    mem_used_mb = round((mem_total_kb - mem_avail_kb) / 1024) if mem_total_kb and mem_avail_kb else None

    disks = []
    disk_parts = kv.get("disk", "").split()
    if len(disk_parts) >= 4 and disk_parts[1].isdigit() and disk_parts[3].isdigit():
        disks.append(
            {
                "mount": "/data",
                "fs": "f2fs",
                "total_gb": round(int(disk_parts[1]) / (1024 * 1024), 1),
                "free_gb": round(int(disk_parts[3]) / (1024 * 1024), 1),
            }
        )

    screen = None
    m_scr = re.search(r"(\d+)\s*x\s*(\d+)", kv.get("screen", ""))
    if m_scr:
        screen = [int(m_scr.group(1)), int(m_scr.group(2))]

    battery = None
    if kv.get("bat_lvl", "").isdigit():
        battery = {"pct": int(kv["bat_lvl"]), "charging": kv.get("bat_ac") == "1"}

    gpus = []
    gpu_raw = kv.get("gpu", "")
    if "GLES:" in gpu_raw:
        after = gpu_raw.split("GLES:", 1)[1].strip()
        parts = [p.strip() for p in after.split(",") if p.strip()]
        vendor = parts[0] if parts else "Mobile"
        gname = parts[1] if len(parts) >= 2 else after
        gpus.append({"name": gname, "vendor": vendor.lower(), "driver": None, "vram_mb": None})

    ip = kv.get("ip") or dev.host
    net = [{"name": "wlan0", "ipv4": ip, "mac": None}] if ip else []
    termux_ssh = bool(ip and probe(ip, 8022, 0.5))
    cursor_active = ANDROID_REMOTE_CONTROL_COMPONENT in kv.get("rc_on", "")

    return {
        "os": {
            "name": f"Android {android_ver}",
            "version": f"API {sdk}" if sdk else android_ver,
            "arch": kv.get("abi") or "arm64-v8a",
        },
        "host": {
            "hostname": model,
            "manufacturer": manufacturer,
            "model": model,
            "user": "shell",
            "uptime_s": uptime_s,
        },
        "cpu": {"name": soc, "cores": cores, "threads": cores, "load_pct": None},
        "mem": {"total_mb": mem_total_mb, "used_mb": mem_used_mb},
        "disks": disks,
        "gpus": gpus,
        "nvidia": None,
        "battery": battery,
        "screen": screen,
        "net": net,
        "top": [],
        "tools": {
            "adb": tgt,
            "termux_ssh": f"port 8022 ({ip})" if termux_ssh else "off (install Termux + sshd for port 8022)",
            "mac_cursor": "active" if cursor_active else "off",
        },
        "collected_at": time.time(),
    }


def adb_push(target: str, paths: list[str], dest: str = "/sdcard/Download/MWSFleet") -> int:
    """Push files/folders to an Android phone via ADB."""
    adb = find_adb()
    if not adb:
        raise RuntimeError("adb not found")
    target_dir = dest or "/sdcard/Download/MWSFleet"
    adb_shell(target, f"mkdir -p {sh_quote(target_dir)}", timeout=10)
    rc = 0
    for p in paths:
        src = Path(p).expanduser().resolve()
        if not src.exists():
            raise RuntimeError(f"no such file: {src}")
        r = subprocess.run([adb, "-s", target, "push", str(src), target_dir], check=False)
        rc = rc or r.returncode
    return rc


def adb_pull(target: str, remote_paths: list[str], dest: str = ".") -> int:
    """Pull files/folders from an Android phone via ADB."""
    adb = find_adb()
    if not adb:
        raise RuntimeError("adb not found")
    out = Path(dest).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    rc = 0
    for rp in remote_paths:
        r = subprocess.run([adb, "-s", target, "pull", rp, str(out)], check=False)
        rc = rc or r.returncode
    return rc


def enroll_android(
    reg: Registry,
    *,
    serial: str | None = None,
    wifi: bool = True,
    name: str | None = None,
    enable_cursor: bool = False,
    log=print,
) -> Device:
    """Enroll a USB or wireless ADB Android phone into the MacWinShare Fleet registry."""
    adb = find_adb()
    if not adb:
        raise RuntimeError(
            "adb is not installed. Install Android Platform Tools (`brew install android-platform-tools`)."
        )
    devices = list_adb_devices()
    if not devices:
        raise RuntimeError(
            "No Android phone found on ADB. Connect via USB (with USB Debugging on) or Wireless Debugging first."
        )
    if serial:
        chosen = next((d for d in devices if d["serial"] == serial), None)
        if not chosen:
            raise RuntimeError(f"ADB device {serial!r} not found (online: {', '.join(d['serial'] for d in devices)})")
    else:
        # Prefer USB connection first (allows enabling tcpip 5555), otherwise first wireless device.
        chosen = next((d for d in devices if d["transport"] == "usb"), devices[0])

    tgt = chosen["serial"]
    hw_serial = adb_shell(tgt, "getprop ro.serialno", timeout=8).out.strip() or tgt
    model = adb_shell(tgt, "getprop ro.product.model", timeout=8).out.strip() or chosen.get("model") or "android"
    ip = phone_wifi_ip(tgt)

    wifi_target = None
    if wifi:
        wifi_target, detected_ip = enable_wifi_adb(tgt, 5555)
        ip = detected_ip or ip
        if wifi_target:
            log(f"  Wi-Fi ADB ready at {wifi_target} (you can unplug USB anytime)")
        elif ip:
            log(f"  Connected via ADB ({tgt}); Wi-Fi IP {ip}")

    if enable_cursor:
        if enable_remote_cursor_service(tgt):
            log("  Enabled MacWin Share Mac cursor & keyboard AccessibilityService on phone")

    dev_name = clean_name(name or model)
    existing = next(
        (d for d in reg.devices.values() if d.os == "android" and (d.adb_serial == hw_serial or d.name == dev_name)),
        None,
    )
    dev_id = existing.id if existing else secrets.token_hex(6)
    if existing and existing.name != dev_name:
        reg.devices.pop(existing.name, None)

    dev = Device(
        name=dev_name,
        id=dev_id,
        os="android",
        user="shell",
        host=ip,
        hostname=model,
        addresses=[ip] if ip else [],
        port=5555,
        mode="one-way",
        admin=False,
        transport="adb",
        adb_serial=hw_serial if hw_serial else tgt,
        enrolled_at=existing.enrolled_at if existing else time.time(),
        last_seen=time.time(),
    )
    report = collect_android_report(dev, wifi_target or tgt)
    from .info import summarize

    dev.summary = summarize(report)
    reg.devices[dev.name] = dev
    reg.save()
    return dev
