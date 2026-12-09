"""CLI subcommands under `mws fleet`."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from . import device_script
from .android_adb import adb_shell, enroll_android, find_adb
from .enroll import (
    DEFAULT_ENROLL_PORT,
    ENROLL_MODES,
    EnrollmentServer,
    _zip_bytes,
    build_oneclick,
    build_package,
    create_enrollment,
    one_liners,
    write_oneclick_suite,
)
from .info import bar, collect, format_report, parse_unix_report, summarize
from .mcp_server import serve_stdio
from .ops import (
    FleetError,
    adopt,
    connect,
    desktop,
    discover,
    forget,
    gpu_status,
    pick_gpu,
    prepare_gpu_command,
    pull,
    push,
    quote_args,
    read_remote_file,
    run_agy,
    set_mode,
    setup_again,
    wake,
    wipe,
)
from .sshx import (
    primary_ipv4,
    ps_quote,
    remote_command_line,
    resolve,
    run_script,
    sh_quote,
    ssh_argv,
    stream,
)
from .store import MODES, Device, Registry, install_ssh_include


def _confirm_prompt(question: str) -> bool:
    if not sys.stdin.isatty():
        return True
    try:
        ans = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return ans in ("", "y", "yes")


def _select_devices(reg: Registry, spec: str) -> list[Device]:
    s = (spec or "all").strip()
    if s.lower() == "all":
        if not reg.devices:
            raise FleetError("no devices enrolled yet (create a package with: mws fleet package)")
        return sorted(reg.devices.values(), key=lambda d: d.name)
    parts = [p.strip() for p in s.split(",") if p.strip()]
    return [reg.get(p) for p in parts]


def _wrap_cwd(dev: Device, cmd: str, cwd: str) -> str:
    if not cwd:
        return cmd
    if dev.is_windows:
        return f"Set-Location -LiteralPath {ps_quote(cwd)}; {cmd}"
    return f"cd {sh_quote(cwd)} && {cmd}"


# ---------------------------------------------------------------------------
# package & enroll
# ---------------------------------------------------------------------------


def cmd_oneclick(args) -> int:
    reg = Registry.load()
    reusable = not args.single_use and (args.name in (None, "", "auto"))
    files, doc = build_oneclick(
        reg,
        output_dir=args.output_dir,
        name=args.name or "auto",
        mode=args.mode,
        default_mode=args.default_mode,
        admin=not args.no_admin,
        keep_awake=not args.no_keep_awake,
        reusable=reusable,
        days=args.days,
        port=args.port,
    )
    folder = next(iter(files.values())).parent
    print(f"Built single-file One-Click installers (NO unzipping needed):\n  {folder}/\n")
    for fname in sorted(k for k in files if k != "HOW-TO-USE.md"):
        print(f"  * {fname}")
    print("\nCopy ONE file to your target device and double-click it:")
    print("  * Connect-Windows-OneWay.cmd        -> 1 double-click + UAC Yes (Mac -> PC)")
    print("  * Connect-Windows-Bidirectional.cmd -> 1 double-click + UAC Yes (Mac <-> PC)")
    print("  * Connect-Windows-OneClick.cmd      -> 1 double-click -> GUI button choice -> UAC Yes")
    print("  * Connect-Mac-*.command             -> 1 double-click on another Mac")
    print("  * Connect-Linux-*.sh                -> run once on Linux")

    if args.reveal and sys.platform == "darwin":
        subprocess.run(["open", str(folder)], check=False)

    if not args.listen:
        print("\nTip: pass `--listen` (or run `./mws fleet enroll`) to auto-register devices live,")
        print("or run `./mws fleet discover` after running the 1-click file.")
        return 0
    return _listen_loop(reg, doc, zip_path=None, oneclick_dir=folder, port=args.port, once=args.once, confirm=False)


def cmd_package(args) -> int:
    reg = Registry.load()
    reusable = not args.single_use and (args.name in (None, "", "auto"))
    zip_path, doc = build_package(
        reg,
        output=args.output,
        name=args.name or "auto",
        mode=args.mode,
        default_mode=args.default_mode,
        admin=not args.no_admin,
        keep_awake=not args.no_keep_awake,
        reusable=reusable,
        days=args.days,
        port=args.port,
    )
    print(f"Built single-file One-Click installers & portable ZIP in:\n  {zip_path.parent}/\n")
    if not args.output:
        if doc["mode"] == "ask":
            print("  One-Click (NO unzip — just copy one file & double-click):")
            print("    * Connect-Windows-OneWay.cmd        (zero prompts: Mac -> PC)")
            print("    * Connect-Windows-Bidirectional.cmd (zero prompts: Mac <-> PC)")
            print("    * Connect-Windows-OneClick.cmd      (GUI button chooser on PC)")
            print("    * Connect-Mac-OneClick.command      (native popup on another Mac)")
            print("    * Connect-Linux-OneClick.sh         (single-file Linux setup)")
        else:
            tag = "OneWay" if doc["mode"] == "one-way" else "Bidirectional"
            print(f"  One-Click (NO unzip): Connect-Windows-{tag}.cmd / Connect-Mac-{tag}.command / Connect-Linux-{tag}.sh")
    print(f"\n  All-in-one ZIP: {zip_path}")

    if args.reveal and sys.platform == "darwin":
        subprocess.run(["open", "-R", str(zip_path)], check=False)

    if not args.listen:
        print("\nTip: pass `--listen` (or run `./mws fleet enroll`) for a 1-click local browser download page.")
        return 0

    return _listen_loop(
        reg,
        doc,
        zip_path=zip_path,
        oneclick_dir=None if args.output else zip_path.parent,
        port=args.port,
        once=args.once,
        confirm=False,
    )


def cmd_enroll(args) -> int:
    reg = Registry.load()
    reusable = args.name in (None, "", "auto")
    doc = create_enrollment(
        reg,
        name=args.name or "auto",
        mode=args.mode,
        default_mode=args.default_mode,
        admin=not args.no_admin,
        keep_awake=not args.no_keep_awake,
        reusable=reusable,
        minutes=args.minutes,
        port=args.port,
    )
    zip_path = None
    oneclick_dir = None
    if not args.no_package:
        from .store import packages_dir
        oneclick_dir = packages_dir()
        write_oneclick_suite(doc, oneclick_dir)
        fname = "MacWinShare-Fleet-Package.zip" if doc["name"] == "auto" else f"MacWinShare-Fleet-{doc['name']}.zip"
        zip_path = oneclick_dir / fname
        zip_path.write_bytes(_zip_bytes(doc))
    return _listen_loop(
        reg,
        doc,
        zip_path=zip_path,
        oneclick_dir=oneclick_dir,
        port=args.port,
        once=args.once,
        confirm=args.confirm,
    )


def _listen_loop(reg: Registry, doc: dict, *, zip_path: Path | None,
                 oneclick_dir: Path | None = None, port: int,
                 once: bool, confirm: bool) -> int:
    srv = EnrollmentServer(
        reg,
        doc,
        port=port,
        confirm=_confirm_prompt if confirm else None,
    )
    if srv.port != doc["mac"]["port"]:
        if zip_path:
            zip_path.write_bytes(_zip_bytes(srv.primary_doc))
        if oneclick_dir:
            write_oneclick_suite(srv.primary_doc, oneclick_dir)

    host_ip = primary_ipv4() or (doc["mac"]["ips"][0] if doc["mac"]["ips"] else doc["mac"]["mdns"])
    cmds = one_liners(srv.primary_doc, host_ip, srv.port)
    srv.start()
    try:
        print("")
        print(f"1-Click Browser Setup (open on the other device):  {cmds['short_url']}")
        if oneclick_dir:
            print(f"Local 1-Click Files                              :  {oneclick_dir}/")
        print("\nOr paste in Windows Administrator PowerShell:")
        print(f"  {cmds['windows_ps']}")
        print("\nOr paste in Linux / macOS Terminal:")
        print(f"  {cmds['unix_sh']}")
        print("\nWaiting for devices to connect (Ctrl-C to stop)...")
        seen = 0
        while True:
            srv.event.wait(timeout=1.0)
            if len(srv.enrolled) > seen:
                seen = len(srv.enrolled)
                srv.event.clear()
                if once:
                    return 0
    except KeyboardInterrupt:
        print("\nStopped enrollment listener.")
        return 0
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# adopt, discover, list, info, mode
# ---------------------------------------------------------------------------


def cmd_adopt(args) -> int:
    reg = Registry.load()
    confirm = None if args.yes else _confirm_prompt
    dev = adopt(
        reg,
        args.host,
        user=args.user,
        name=args.name,
        mode=args.mode,
        port=args.port,
        admin=not args.no_admin,
        keep_awake=args.keep_awake,
        confirm=confirm,
    )
    print(f"\nAdopted '{dev.name}' ({dev.os}, {dev.mode}) at {dev.host}. Try: ssh {dev.name}")
    return 0


def cmd_discover(args) -> int:
    reg = Registry.load()
    print("Scanning local network for fleet devices...")
    found = discover(reg, user=args.user, trust_unmatched=args.trust_any)
    if not found:
        print("No new fleet devices found on the local subnet.")
        return 0
    print(f"\nDiscovered and registered {len(found)} device(s): " + ", ".join(d.name for d in found))
    return 0


def cmd_list(args) -> int:
    reg = Registry.load()
    install_ssh_include()
    devs = sorted(reg.devices.values(), key=lambda d: d.name)
    if not devs:
        if args.json:
            print("[]")
            return 0
        print("No devices enrolled yet.")
        print("  Build an installable package : ./mws fleet package")
        print("  Or live one-liner enrollment : ./mws fleet enroll")
        print("  Or adopt an SSH host now     : ./mws fleet adopt <ip> --user <username>")
        return 0

    def check(d: Device) -> tuple[Device, str | None]:
        return d, resolve(d, reg, scan=False)

    with ThreadPoolExecutor(max_workers=min(8, len(devs))) as pool:
        results = list(pool.map(check, devs))

    if args.json:
        out = []
        for d, host in results:
            row = asdict(d)
            row["online"] = bool(host)
            row["active_host"] = host or d.host
            out.append(row)
        print(json.dumps(out, indent=2))
        return 0

    print(f"{'NAME':<18} {'STATE':<8} {'OS':<9} {'MODE':<14} {'ADDRESS':<16} {'HARDWARE / GPU'}")
    print("-" * 96)
    for d, host in results:
        state = "online" if host else "offline"
        addr = host or d.host or "?"
        s = d.summary or {}
        mem = f"{s['mem_mb'] / 1024:.0f} GB" if s.get("mem_mb") else ""
        gpus = s.get("gpus") or []
        gpu_tag = ""
        if s.get("nvidia") and gpus:
            gpu_tag = f"NVIDIA: {gpus[0]}"
        elif gpus:
            gpu_tag = gpus[0]
        hw = " · ".join(x for x in [s.get("cpu"), mem, gpu_tag] if x) or (d.hostname or "")
        print(f"{d.name:<18} {state:<8} {d.os:<9} {d.mode:<14} {addr:<16} {hw}")
    return 0


def cmd_info(args) -> int:
    reg = Registry.load()
    devs = _select_devices(reg, args.device or "all")

    def once() -> int:
        reports = {}
        blocks = []
        for d in devs:
            host = resolve(d, reg, scan=(len(devs) == 1))
            if not host:
                if args.json:
                    reports[d.name] = {"online": False, "last_host": d.host}
                else:
                    blocks.append(f"{d.name}  (offline; last seen at {d.host or '?'})")
                continue
            rep = collect(d, host)
            d.summary = summarize(rep)
            reports[d.name] = rep
            blocks.append(format_report(d.name, rep))
        reg.save()
        if args.json:
            print(json.dumps(reports if len(devs) > 1 else next(iter(reports.values())), indent=2))
        else:
            print("\n\n".join(blocks))
        return 0

    if args.watch is None:
        return once()
    interval = max(1.0, float(args.watch))
    try:
        while True:
            if sys.stdout.isatty():
                sys.stdout.write("\033[2J\033[H")
            once()
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


def cmd_local_info(args) -> int:
    out = subprocess.run(["sh", "-c", device_script("info-unix.sh")], capture_output=True, text=True, check=False).stdout
    rep = parse_unix_report(out)
    rep["collected_at"] = time.time()
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(format_report("mac", rep))
    return 0


def cmd_mode(args) -> int:
    reg = Registry.load()
    dev = reg.get(args.device)
    if not args.mode:
        print(f"{dev.name}: {dev.mode}")
        return 0
    dev, host = connect(reg, args.device)
    set_mode(reg, dev, args.mode, host=host)
    return 0


# ---------------------------------------------------------------------------
# ssh, run, desktop, agy, tunnel
# ---------------------------------------------------------------------------


def cmd_ssh(args) -> int:
    reg = Registry.load()
    install_ssh_include()
    dev, host = connect(reg, args.device)
    extra = list(args.ssh_args or [])
    if extra and extra[0] == "--":
        extra = extra[1:]
    if dev.is_adb:
        adb = find_adb()
        if not adb:
            raise FleetError("adb not found (brew install android-platform-tools)")
        argv = [adb, "-s", host, "shell"] + extra
        return subprocess.call(argv)
    argv = ssh_argv(dev, host, tty=not bool(extra), batch=False, extra=tuple())
    # Remove trailing dev.name so extra args/command follow properly
    base = argv[:-1] + [dev.name] + extra
    return subprocess.call(base)


def cmd_android_enroll(args) -> int:
    reg = Registry.load()
    dev = enroll_android(
        reg,
        serial=args.serial,
        wifi=not args.no_wifi,
        name=args.name,
        enable_cursor=args.enable_cursor,
    )
    if args.json:
        print(json.dumps(asdict(dev), indent=2))
        return 0
    print(f"\nEnrolled Android phone '{dev.name}' ({dev.hostname}) at {dev.host or dev.adb_serial}.")
    print(f"  Interactive shell : ./mws fleet ssh {dev.name}")
    print(f"  Run command       : ./mws fleet run {dev.name} \"uname -a\"")
    print(f"  Phone telemetry   : ./mws fleet info {dev.name}")
    return 0


def cmd_run(args) -> int:
    reg = Registry.load()
    devs = _select_devices(reg, args.device)
    cmd_parts = list(args.cmd or [])
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]

    script_text = Path(args.script).expanduser().read_text(encoding="utf-8") if args.script else None
    if not script_text and not cmd_parts:
        raise FleetError("pass a command to run or --script <path>")

    def run_one(d: Device, prefix: str | None) -> int:
        host = resolve(d, reg, scan=(len(devs) == 1))
        if not host:
            print(f"{prefix or ''}{d.name}: offline (last seen at {d.host or '?'})", file=sys.stderr)
            return 255
        if d.is_adb:
            body = script_text if script_text is not None else " ".join(cmd_parts)
            body = _wrap_cwd(d, body, args.cwd or "")
            res = adb_shell(host, body, timeout=args.timeout)
            if prefix:
                for ln in (res.out + res.err).splitlines():
                    print(f"{prefix}{ln}")
            else:
                if res.out:
                    sys.stdout.write(res.out)
                if res.err:
                    sys.stderr.write(res.err)
            return res.rc
        if script_text is not None:
            body = _wrap_cwd(d, script_text, args.cwd or "")
            res = run_script(d, body, host, sudo=args.sudo, timeout=args.timeout)
            if prefix:
                for ln in (res.out + res.err).splitlines():
                    print(f"{prefix}{ln}")
            else:
                if res.out:
                    sys.stdout.write(res.out)
                if res.err:
                    sys.stderr.write(res.err)
            return res.rc
        joined = quote_args(cmd_parts, d.is_windows and args.shell != "cmd")
        joined = _wrap_cwd(d, joined, args.cwd or "")
        remote = remote_command_line(d, joined, shell=args.shell, sudo=args.sudo)
        return stream(d, remote, host, tty=args.tty and len(devs) == 1, prefix=prefix)

    if len(devs) == 1:
        return run_one(devs[0], None)
    width = max(len(d.name) for d in devs)
    with ThreadPoolExecutor(max_workers=min(8, len(devs))) as pool:
        codes = list(pool.map(lambda d: run_one(d, f"[{d.name:<{width}}] "), devs))
    return next((c for c in codes if c != 0), 0)


def cmd_desktop(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    parts = list(args.cmd or [])
    if parts and parts[0] == "--":
        parts = parts[1:]
    if not parts:
        raise FleetError("pass a command to run on the device's desktop")
    command = _wrap_cwd(dev, quote_args(parts, dev.is_windows), args.cwd or "")
    res = desktop(dev, host, command, wait=not args.no_wait, timeout=args.timeout)
    if res.out:
        sys.stdout.write(res.out)
    if res.err:
        sys.stderr.write(res.err)
    return res.rc


def cmd_agy(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    extra = list(args.extra or [])
    if extra and extra[0] == "--":
        extra = extra[1:]
    res = run_agy(
        dev,
        host,
        args.prompt,
        cwd=args.cwd or "",
        conversation=args.conversation or "",
        timeout=args.timeout,
        extra_args=extra,
    )
    if res.out:
        sys.stdout.write(res.out)
    if res.err:
        sys.stderr.write(res.err)
    return res.rc


def cmd_tunnel(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    forwards: list[str] = []
    labels: list[str] = []
    for spec in args.ports:
        if ":" in spec:
            local_p, remote_p = spec.split(":", 1)
        else:
            local_p = remote_p = spec
        if not (local_p.isdigit() and remote_p.isdigit()):
            raise FleetError(f"port spec must be PORT or LOCAL:REMOTE, got {spec!r}")
        forwards += ["-L", f"127.0.0.1:{local_p}:127.0.0.1:{remote_p}"]
        labels.append(f"  http://127.0.0.1:{local_p}  ->  {dev.name}:127.0.0.1:{remote_p}")
    argv = ssh_argv(dev, host, batch=True, extra=("-N", "-o", "ExitOnForwardFailure=yes") + tuple(forwards))
    print(f"Forwarding to {dev.name} ({host}) — press Ctrl-C to stop:")
    print("\n".join(labels))
    try:
        return subprocess.call(argv)
    except KeyboardInterrupt:
        return 0


# ---------------------------------------------------------------------------
# push, pull, cat
# ---------------------------------------------------------------------------


def cmd_push(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    rc = push(dev, host, args.paths, dest=args.dest or "", include_all=args.all)
    if rc == 0:
        print(f"Pushed {len(args.paths)} item(s) to {dev.name}:{args.dest or 'MWSFleet'}")
    return rc


def cmd_pull(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    rc = pull(dev, host, args.paths, dest=args.dest)
    if rc == 0:
        print(f"Pulled {len(args.paths)} item(s) from {dev.name} into {args.dest}")
    return rc


def cmd_cat(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    sys.stdout.write(read_remote_file(dev, host, args.path, start_line=args.start, max_lines=args.lines))
    return 0


# ---------------------------------------------------------------------------
# gpu & gpu-run
# ---------------------------------------------------------------------------


def cmd_gpu(args) -> int:
    reg = Registry.load()
    devs = _select_devices(reg, args.device or "all")

    def once() -> int:
        all_gpus: list[dict] = []
        def query(d: Device) -> list[dict]:
            h = resolve(d, reg, scan=False)
            return gpu_status(d, h) if h else []
        with ThreadPoolExecutor(max_workers=min(8, len(devs))) as pool:
            for g in pool.map(query, devs):
                all_gpus.extend(g)
        best = pick_gpu(all_gpus)
        if args.json:
            print(json.dumps({"gpus": all_gpus, "recommended": best}, indent=2))
            return 0
        if not all_gpus:
            print("No NVIDIA GPUs detected on currently online fleet devices.")
            return 0
        for g in all_gpus:
            mark = "  <-- best available" if best and g == best else ""
            used = g.get("mem_used_mb") or 0
            tot = g.get("mem_total_mb") or 0
            util = g.get("util_pct")
            print(f"{g['device']} [GPU {g['index']}]  {g['name']}{mark}")
            print(f"  Util [{bar(util)}] {util}%   VRAM {used / 1024:.1f} / {tot / 1024:.1f} GB   Temp {g.get('temp_c')} C")
        return 0

    if args.watch is None:
        return once()
    interval = max(1.0, float(args.watch))
    try:
        while True:
            if sys.stdout.isatty():
                sys.stdout.write("\033[2J\033[H")
            once()
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


def cmd_gpu_run(args) -> int:
    reg = Registry.load()
    parts = list(args.cmd or [])
    if parts and parts[0] == "--":
        parts = parts[1:]
    script_text = Path(args.script).expanduser().read_text(encoding="utf-8") if args.script else None
    if not script_text and not parts:
        raise FleetError("pass a GPU command to run or --script <path>")

    if args.device:
        dev, host = connect(reg, args.device)
        gpus = gpu_status(dev, host)
        if args.gpu is not None:
            gpu_idx = args.gpu
        else:
            best = pick_gpu(gpus)
            gpu_idx = best["index"] if best else 0
    else:
        if not reg.devices:
            raise FleetError("no devices enrolled yet")
        all_gpus: list[dict] = []
        online: dict[str, tuple[Device, str]] = {}
        for d in reg.devices.values():
            h = resolve(d, reg, scan=False)
            if h:
                online[d.name] = (d, h)
                all_gpus.extend(gpu_status(d, h))
        best = pick_gpu(all_gpus)
        if not best:
            raise FleetError("no online fleet device has an NVIDIA GPU (pass --device <name> to force a machine)")
        dev, host = online[best["device"]]
        gpu_idx = args.gpu if args.gpu is not None else best["index"]
        free_gb = ((best.get("mem_total_mb") or 0) - (best.get("mem_used_mb") or 0)) / 1024.0
        print(f"==> Selected {dev.name} GPU {gpu_idx}: {best['name']} ({free_gb:.1f} GB VRAM free)", file=sys.stderr)

    cwd = args.cwd or ""
    if args.push:
        dest = cwd or "MWSFleet"
        print(f"==> Syncing {len(args.push)} path(s) to {dev.name}:{dest}...", file=sys.stderr)
        rc = push(dev, host, args.push, dest=dest)
        if rc != 0:
            return rc
        if not cwd and len(args.push) == 1 and Path(args.push[0]).expanduser().is_dir():
            sep = "\\" if dev.is_windows else "/"
            cwd = f"MWSFleet{sep}{Path(args.push[0]).expanduser().resolve().name}"

    if script_text is not None:
        raw_cmd = script_text
        full_cmd = prepare_gpu_command(dev, raw_cmd, gpu_idx, cwd=cwd)
        res = desktop(dev, host, full_cmd, wait=True, timeout=args.timeout) if args.desktop else run_script(dev, full_cmd, host, timeout=args.timeout)
        if res.out:
            sys.stdout.write(res.out)
        if res.err:
            sys.stderr.write(res.err)
        rc = res.rc
    else:
        raw_cmd = quote_args(parts, dev.is_windows)
        full_cmd = prepare_gpu_command(dev, raw_cmd, gpu_idx, cwd=cwd)
        if args.desktop:
            res = desktop(dev, host, full_cmd, wait=True, timeout=args.timeout)
            if res.out:
                sys.stdout.write(res.out)
            if res.err:
                sys.stderr.write(res.err)
            rc = res.rc
        else:
            remote = remote_command_line(dev, full_cmd)
            rc = stream(dev, remote, host)

    if rc == 0 and args.pull:
        print(f"==> Pulling {len(args.pull)} output path(s) to {args.pull_dest}...", file=sys.stderr)
        rc = pull(dev, host, args.pull, dest=args.pull_dest)
    return rc


# ---------------------------------------------------------------------------
# setup, wake, forget, tokens, mcp
# ---------------------------------------------------------------------------


def cmd_setup(args) -> int:
    reg = Registry.load()
    dev, host = connect(reg, args.device)
    setup_again(reg, dev, host, keep_awake=args.keep_awake, admin=not args.no_admin)
    print(f"Re-applied setup on {dev.name}.")
    return 0


def cmd_wake(args) -> int:
    reg = Registry.load()
    dev = reg.get(args.device)
    if not dev.macs:
        raise FleetError(f"no MAC addresses recorded for {dev.name}")
    n = wake(dev)
    print(f"Sent {n} Wake-on-LAN packet(s) to {dev.name} ({', '.join(dev.macs)}).")
    return 0


def cmd_forget(args) -> int:
    reg = Registry.load()
    dev = reg.get(args.device)
    if args.wipe:
        host = resolve(dev, reg, scan=False)
        if not host:
            raise FleetError(f"{dev.name} is offline; cannot --wipe remotely (omit --wipe to forget locally)")
        wipe(dev, host)
    forget(reg, dev)
    print(f"Forgot {dev.name}.")
    return 0


def cmd_tokens(args) -> int:
    reg = Registry.load()
    if args.revoke_all:
        n = len(reg.pending)
        reg.pending.clear()
        reg.save()
        print(f"Revoked {n} active package/enrollment token(s).")
        return 0
    if not reg.pending:
        print("No active enrollment tokens.")
        return 0
    for tok, meta in reg.pending.items():
        rem_days = max(0.0, (float(meta.get("expires", 0)) - time.time()) / 86400.0)
        print(f"{tok[:8]}...  mode={meta.get('mode')}  name={meta.get('name')}  reusable={meta.get('reusable')}  expires_in={rem_days:.1f}d")
    return 0


def cmd_mcp(args) -> int:
    if args.print_config:
        mws_bin = str((Path(__file__).resolve().parents[2] / "mws").resolve())
        cfg = {
            "mcpServers": {
                "mws-fleet": {
                    "command": mws_bin,
                    "args": ["fleet", "mcp"],
                }
            }
        }
        print(json.dumps(cfg, indent=2))
        return 0
    return serve_stdio()


# ---------------------------------------------------------------------------
# parser registration
# ---------------------------------------------------------------------------


def add_fleet_parser(subparsers) -> None:
    fleet = subparsers.add_parser(
        "fleet",
        help="connect and control your other Windows, Linux and Mac machines (SSH, files, desktop, NVIDIA GPU)",
    )
    fsub = fleet.add_subparsers(dest="fleet_command")

    # oneclick
    ocl = fsub.add_parser("oneclick", help="build single-file One-Click installers (no unzipping needed)")
    ocl.add_argument("--mode", choices=ENROLL_MODES, default="ask",
                     help="generate all 3 variants ('ask', default) or lock to 'one-way' / 'bidirectional'")
    ocl.add_argument("--default-mode", choices=MODES, default="one-way")
    ocl.add_argument("--name", default="auto", help="preset device name, or 'auto' for hostname")
    ocl.add_argument("-o", "--output-dir", help="folder for generated 1-click files (default: ~/MacWinShare/Fleet)")
    ocl.add_argument("--single-use", action="store_true")
    ocl.add_argument("--no-admin", action="store_true")
    ocl.add_argument("--no-keep-awake", action="store_true")
    ocl.add_argument("--days", type=float, default=365.0)
    ocl.add_argument("--port", type=int, default=DEFAULT_ENROLL_PORT)
    ocl.add_argument("--listen", action="store_true", help="also open the live 1-click web page & callback listener")
    ocl.add_argument("--once", action="store_true")
    ocl.add_argument("--reveal", action="store_true", help="open the folder in Finder")
    ocl.set_defaults(fleet_func=cmd_oneclick)

    # package
    pkg = fsub.add_parser("package", help="build an installable multi-device .zip package")
    pkg.add_argument("--mode", choices=ENROLL_MODES, default="ask",
                     help="control policy: 'ask' inside installer (default), or lock to 'one-way' / 'bidirectional'")
    pkg.add_argument("--default-mode", choices=MODES, default="one-way",
                     help="default choice when --mode=ask (default: one-way)")
    pkg.add_argument("--name", default="auto", help="preset device name, or 'auto' for per-device naming")
    pkg.add_argument("-o", "--output", help="where to write the .zip package")
    pkg.add_argument("--single-use", action="store_true", help="expire token after one device")
    pkg.add_argument("--no-admin", action="store_true", help="do not configure passwordless sudo on Unix")
    pkg.add_argument("--no-keep-awake", action="store_true", help="do not disable AC sleep during setup")
    pkg.add_argument("--days", type=float, default=365.0, help="package token validity in days (default 365)")
    pkg.add_argument("--port", type=int, default=DEFAULT_ENROLL_PORT, help="callback port on this Mac")
    pkg.add_argument("--listen", action="store_true", help="also listen right now for connecting devices")
    pkg.add_argument("--once", action="store_true", help="with --listen, stop after the first device connects")
    pkg.add_argument("--reveal", action="store_true", help="reveal the built .zip in Finder")
    pkg.set_defaults(fleet_func=cmd_package)

    # enroll
    enr = fsub.add_parser("enroll", help="start live LAN installer server (one-liners + browser ZIP download)")
    enr.add_argument("--mode", choices=ENROLL_MODES, default="ask",
                     help="'ask' on device (default), 'one-way', or 'bidirectional'")
    enr.add_argument("--default-mode", choices=MODES, default="one-way")
    enr.add_argument("--name", default="auto", help="preset device name (default: auto)")
    enr.add_argument("--minutes", type=float, default=1440.0, help="token lifetime in minutes (default 1440)")
    enr.add_argument("--port", type=int, default=DEFAULT_ENROLL_PORT)
    enr.add_argument("--no-admin", action="store_true")
    enr.add_argument("--no-keep-awake", action="store_true")
    enr.add_argument("--no-package", action="store_true", help="do not also write the .zip file to disk")
    enr.add_argument("--once", action="store_true", help="stop after one device enrolls")
    enr.add_argument("--confirm", action="store_true", help="prompt on this Mac before accepting each callback")
    enr.set_defaults(fleet_func=cmd_enroll)

    # android-enroll
    and_p = fsub.add_parser("android-enroll", help="connect an Android phone via USB/Wi-Fi ADB for terminal, shell, and telemetry")
    and_p.add_argument("--serial", help="specific ADB serial (auto-detects USB or wireless phone if omitted)")
    and_p.add_argument("--name", help="fleet alias for this phone")
    and_p.add_argument("--no-wifi", action="store_true", help="keep USB ADB only (do not switch to Wi-Fi tcpip:5555)")
    and_p.add_argument("--enable-cursor", action="store_true", help="also enable MacWin Share cursor & keyboard AccessibilityService")
    and_p.add_argument("--json", action="store_true")
    and_p.set_defaults(fleet_func=cmd_android_enroll)

    # adopt
    adp = fsub.add_parser("adopt", help="adopt an existing SSH-reachable machine directly")
    adp.add_argument("host", help="IP address or hostname")
    adp.add_argument("-u", "--user", required=True, help="remote login username")
    adp.add_argument("-n", "--name", help="fleet alias for this device")
    adp.add_argument("-p", "--port", type=int, default=22, help="SSH port (default 22; Termux uses 8022)")
    adp.add_argument("--mode", choices=MODES, default="one-way")
    adp.add_argument("--no-admin", action="store_true")
    adp.add_argument("--keep-awake", action="store_true")
    adp.add_argument("-y", "--yes", action="store_true", help="trust host key without interactive prompt")
    adp.set_defaults(fleet_func=cmd_adopt)

    # discover
    dsc = fsub.add_parser("discover", help="scan LAN for devices where the fleet package was installed")
    dsc.add_argument("-u", "--user", help="optional username hint")
    dsc.add_argument("--trust-any", action="store_true", help="also adopt devices whose fleet key matches even if token expired")
    dsc.set_defaults(fleet_func=cmd_discover)

    # list / ls
    for alias in ("list", "ls"):
        lst = fsub.add_parser(alias, help="list enrolled devices and live status")
        lst.add_argument("--json", action="store_true")
        lst.set_defaults(fleet_func=cmd_list)

    # info & local-info
    inf = fsub.add_parser("info", help="detailed CPU, RAM, disk, network, process and NVIDIA GPU report")
    inf.add_argument("device", nargs="?", default="all", help="device name, comma list, or 'all'")
    inf.add_argument("--json", action="store_true")
    inf.add_argument("-w", "--watch", nargs="?", const=2.0, type=float, metavar="SECS",
                     help="refresh live every N seconds (default 2)")
    inf.set_defaults(fleet_func=cmd_info)

    linf = fsub.add_parser("local-info", help="print this Mac's own system report")
    linf.add_argument("--json", action="store_true")
    linf.set_defaults(fleet_func=cmd_local_info)

    # mode
    mod = fsub.add_parser("mode", help="view or switch a device between one-way and bidirectional control")
    mod.add_argument("device", help="enrolled device name")
    mod.add_argument("mode", nargs="?", choices=MODES, help="'one-way' or 'bidirectional'")
    mod.set_defaults(fleet_func=cmd_mode)

    # ssh
    sh_p = fsub.add_parser("ssh", help="open an interactive SSH session to a device")
    sh_p.add_argument("device", help="enrolled device name")
    sh_p.add_argument("ssh_args", nargs=argparse.REMAINDER, help="optional extra arguments for ssh")
    sh_p.set_defaults(fleet_func=cmd_ssh)

    # run
    run_p = fsub.add_parser("run", help="run a command or local script on one or all devices")
    run_p.add_argument("device", help="device name, comma-separated names, or 'all'")
    run_p.add_argument("-s", "--script", help="local script file (.ps1 or .sh) to execute remotely")
    run_p.add_argument("-C", "--cwd", help="remote working directory")
    run_p.add_argument("--sudo", action="store_true", help="use passwordless sudo on Linux/macOS")
    run_p.add_argument("--shell", choices=("auto", "cmd"), default="auto")
    run_p.add_argument("-t", "--tty", action="store_true", help="allocate a pseudo-terminal")
    run_p.add_argument("--timeout", type=float, default=300.0)
    run_p.add_argument("cmd", nargs=argparse.REMAINDER, help="command to run")
    run_p.set_defaults(fleet_func=cmd_run)

    # desktop
    dsk = fsub.add_parser("desktop", help="run a command inside the device's signed-in desktop session")
    dsk.add_argument("device", help="enrolled device name")
    dsk.add_argument("-C", "--cwd", help="remote working directory")
    dsk.add_argument("--no-wait", action="store_true", help="launch detached without waiting for output")
    dsk.add_argument("--timeout", type=float, default=600.0)
    dsk.add_argument("cmd", nargs=argparse.REMAINDER, help="command to run")
    dsk.set_defaults(fleet_func=cmd_desktop)

    # agy
    agy_p = fsub.add_parser("agy", help="run headless Antigravity (agy -p) in the device's signed-in session")
    agy_p.add_argument("device", help="enrolled device name")
    agy_p.add_argument("prompt", help="task prompt for agy")
    agy_p.add_argument("-C", "--cwd", help="remote project directory")
    agy_p.add_argument("--conversation", help="continue an existing conversation ID")
    agy_p.add_argument("--timeout", type=float, default=900.0)
    agy_p.add_argument("extra", nargs=argparse.REMAINDER, help="extra flags passed to agy")
    agy_p.set_defaults(fleet_func=cmd_agy)

    # push & pull & cat
    psh = fsub.add_parser("push", help="compress and stream local files/folders to a device")
    psh.add_argument("device", help="enrolled device name")
    psh.add_argument("paths", nargs="+", help="local files or folders")
    psh.add_argument("-d", "--dest", help="remote destination directory (default: ~/MWSFleet)")
    psh.add_argument("--all", action="store_true", help="include node_modules, .venv, target, etc.")
    psh.set_defaults(fleet_func=cmd_push)

    pll = fsub.add_parser("pull", help="compress and stream remote files/folders back to this Mac")
    pll.add_argument("device", help="enrolled device name")
    pll.add_argument("paths", nargs="+", help="remote files or folders")
    pll.add_argument("-d", "--dest", default=".", help="local destination directory (default: .)")
    pll.set_defaults(fleet_func=cmd_pull)

    cat_p = fsub.add_parser("cat", help="read lines from a text file on a device")
    cat_p.add_argument("device", help="enrolled device name")
    cat_p.add_argument("path", help="remote file path")
    cat_p.add_argument("--start", type=int, default=1, help="1-based start line")
    cat_p.add_argument("-n", "--lines", type=int, default=200, help="max lines")
    cat_p.set_defaults(fleet_func=cmd_cat)

    # gpu & gpu-run
    gpu_p = fsub.add_parser("gpu", help="show live NVIDIA GPU usage across your fleet")
    gpu_p.add_argument("device", nargs="?", default="all", help="device name or 'all'")
    gpu_p.add_argument("--json", action="store_true")
    gpu_p.add_argument("-w", "--watch", nargs="?", const=2.0, type=float, metavar="SECS")
    gpu_p.set_defaults(fleet_func=cmd_gpu)

    grn = fsub.add_parser("gpu-run", help="run a workload on the best available NVIDIA GPU in the fleet")
    grn.add_argument("-d", "--device", help="specific device (auto-selects best NVIDIA GPU if omitted)")
    grn.add_argument("-g", "--gpu", type=int, help="specific GPU index (auto-selects freest VRAM if omitted)")
    grn.add_argument("--push", nargs="+", metavar="PATH", help="push local files/folders before running")
    grn.add_argument("-C", "--cwd", help="remote working directory")
    grn.add_argument("--pull", nargs="+", metavar="REMOTE_PATH", help="pull output files/folders after completion")
    grn.add_argument("--pull-dest", default=".", help="local folder for --pull outputs (default: .)")
    grn.add_argument("-s", "--script", help="local script file to run on the GPU machine")
    grn.add_argument("--desktop", action="store_true", help="run in desktop session (for GUI/Vulkan/DirectX/OptiX)")
    grn.add_argument("--timeout", type=float, default=3600.0)
    grn.add_argument("cmd", nargs=argparse.REMAINDER, help="command to run")
    grn.set_defaults(fleet_func=cmd_gpu_run)

    # tunnel
    tun = fsub.add_parser("tunnel", help="forward remote ports (Ollama, ComfyUI, Jupyter, web) to localhost")
    tun.add_argument("device", help="enrolled device name")
    tun.add_argument("ports", nargs="+", help="PORT or LOCAL_PORT:REMOTE_PORT (e.g. 11434 8188:8188)")
    tun.set_defaults(fleet_func=cmd_tunnel)

    # setup, wake, forget, tokens, mcp
    stp = fsub.add_parser("setup", help="re-run one-time setup on an enrolled device")
    stp.add_argument("device")
    stp.add_argument("--keep-awake", action="store_true")
    stp.add_argument("--no-admin", action="store_true")
    stp.set_defaults(fleet_func=cmd_setup)

    wak = fsub.add_parser("wake", help="wake a sleeping device via Wake-on-LAN")
    wak.add_argument("device")
    wak.set_defaults(fleet_func=cmd_wake)

    fgt = fsub.add_parser("forget", help="remove a device from the fleet (and optionally --wipe it)")
    fgt.add_argument("device")
    fgt.add_argument("--wipe", action="store_true", help="also remove the Mac's key, task and firewall rule on the device")
    fgt.set_defaults(fleet_func=cmd_forget)

    tok = fsub.add_parser("tokens", help="list or revoke active package enrollment tokens")
    tok.add_argument("--revoke-all", action="store_true")
    tok.set_defaults(fleet_func=cmd_tokens)

    mcp_p = fsub.add_parser("mcp", help="run the MacWinShare Fleet MCP server over stdio")
    mcp_p.add_argument("--print-config", action="store_true", help="print JSON config snippet for MCP clients")
    mcp_p.set_defaults(fleet_func=cmd_mcp)

    def dispatch(args) -> int:
        fn = getattr(args, "fleet_func", None)
        if fn is None:
            fleet.print_help()
            return 0
        try:
            return fn(args)
        except (FleetError, KeyError, ValueError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            print(f"fleet: {msg}", file=sys.stderr)
            return 1

    fleet.set_defaults(func=dispatch)
