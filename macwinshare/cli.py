"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .clipboard import ClipItem, get_backend
from .config import Config, config_path, generate_secret, load_config, save_config
from .crypto import crypto_available, fingerprint
from .util import (
    clear_pid,
    current_platform,
    home_dir,
    human_bytes,
    log_path,
    read_pid,
    received_dir,
    setup_logging,
    terminate_process,
    write_pid,
)

BANNER = f"MacWinShare {__version__}"


def _bool(value: str) -> bool:
    v = value.strip().lower()
    if v in ("1", "true", "yes", "on", "y"):
        return True
    if v in ("0", "false", "no", "off", "n"):
        return False
    raise ValueError(f"expected true/false, got {value!r}")


# ---------------------------------------------------------------------------
# start / stop / status
# ---------------------------------------------------------------------------


def cmd_start(args) -> int:
    from .node import Node

    cfg = load_config()
    if args.verbose:
        cfg.verbose = True
    log = setup_logging(verbose=cfg.verbose, to_stderr=not args.quiet)

    if not crypto_available():
        print(
            "The 'cryptography' package is required for encrypted transport.\n"
            f"  {sys.executable} -m pip install cryptography",
            file=sys.stderr,
        )
        return 2

    existing = read_pid()
    if existing and not args.allow_multiple:
        print(f"MacWinShare is already running (pid {existing}).", file=sys.stderr)
        print("Use 'stop' first, or pass --allow-multiple.", file=sys.stderr)
        return 1

    node = Node(cfg)

    def handle_signal(signum, _frame):
        log.info("signal %s received; shutting down", signum)
        node.shutdown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, OSError):
            pass  # not on the main thread, or unsupported

    write_pid()
    if not args.quiet:
        print(f"{BANNER} - watching the clipboard. Ctrl+C to stop.")
        print(f"pairing fingerprint: {fingerprint(cfg.secret)}")
        print(f"received files go to: {received_dir()}")
    try:
        node.run()
    finally:
        clear_pid()
    return 0


def cmd_stop(args) -> int:
    pid = read_pid()
    if not pid:
        print("MacWinShare is not running.")
        clear_pid()
        return 0
    if not terminate_process(pid):
        print(f"Could not stop pid {pid}.", file=sys.stderr)
        return 1
    for _ in range(40):
        if not read_pid():
            break
        time.sleep(0.1)
    clear_pid()
    print(f"Stopped (pid {pid}).")
    return 0


def _tail(path: Path, lines: int) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return content[-lines:]


def cmd_status(args) -> int:
    from .autostart import describe as autostart_describe

    cfg = load_config()
    pid = read_pid()

    print(BANNER)
    print(f"  state:        {'running (pid %d)' % pid if pid else 'stopped'}")
    print(f"  device:       {cfg.device_name}  [{cfg.device_id}]")
    print(f"  platform:     {current_platform()}")
    print(f"  fingerprint:  {fingerprint(cfg.secret)}")
    print(f"  ports:        tcp {cfg.tcp_port}, udp {cfg.udp_port}")
    kinds = [
        name
        for name, enabled in (
            ("text", cfg.sync_text),
            ("images", cfg.sync_images),
            ("files", cfg.sync_files),
        )
        if enabled
    ]
    print(f"  syncing:      {', '.join(kinds) or 'nothing'}")
    direction = []
    if cfg.send_enabled:
        direction.append("send")
    if cfg.receive_enabled:
        direction.append("receive")
    print(f"  direction:    {', '.join(direction) or 'disabled'}"
          + ("  (paused from the menu bar)" if cfg.clipboard_paused else ""))
    print(f"  size limit:   {human_bytes(cfg.max_payload_bytes)} (local Wi-Fi / LAN)")
    print("  network:      local Wi-Fi / LAN only (end-to-end encrypted)")

    if cfg.input_share_enabled:
        note = "on"
        if current_platform() == "macos":
            from .inputshare.controller import permission_report

            granted, _ = permission_report()
            note = "on" if granted else "on, but macOS permissions are missing"
        else:
            note = "on (but only macOS can drive; this machine can be controlled)"
        print(f"  input share:  {note}")
    else:
        print("  input share:  off")
    if not cfg.input_accept:
        print("  remote input: refused (input_accept=false)")
    print(f"  received to:  {received_dir()}")
    print(f"  config:       {config_path()}")
    for line in autostart_describe().splitlines():
        print(f"  {line}")

    recent = [ln for ln in _tail(log_path(), 200) if " -> " in ln or " <- " in ln]
    if recent:
        print("\n  recent transfers:")
        for line in recent[-8:]:
            print(f"    {line}")
    return 0


def cmd_log(args) -> int:
    for line in _tail(log_path(), args.lines):
        print(line)
    return 0


# ---------------------------------------------------------------------------
# pairing
# ---------------------------------------------------------------------------


def _read_code_file(path: str) -> str:
    """Read a pairing code from a file, then remove the file.

    The Windows installer uses this rather than passing the code as an argument:
    a process command line is readable by anything else on the machine, and the
    pairing code is the whole security of the group. The file is deleted whether
    or not the code turns out to be usable, so a failed install does not leave
    the secret lying in the temp directory.
    """
    file = Path(path)
    try:
        return file.read_text(encoding="utf-8").strip()
    finally:
        try:
            file.unlink()
        except OSError:
            pass


def cmd_pair(args) -> int:
    cfg = load_config()

    code = args.code
    if getattr(args, "from_file", None):
        if code:
            print("Give either a code or --from-file, not both.")
            return 2
        try:
            code = _read_code_file(args.from_file)
        except OSError as exc:
            print(f"Could not read the pairing code: {exc}")
            return 1
        if not code:
            print("The pairing code file was empty.")
            return 1

    if args.new:
        cfg.secret = generate_secret()
        save_config(cfg)
        print("New pairing code generated. Every device must be updated.\n")
    elif code:
        cfg.secret = code.strip()
        save_config(cfg)
        print("Pairing code saved.\n")

    print(f"pairing code:  {cfg.secret}")
    print(f"fingerprint:   {fingerprint(cfg.secret)}")
    print()
    print("On the other device, run:")
    print(f"  python3 run.py pair \"{cfg.secret}\"")
    print()
    print("Both devices must show the same fingerprint. Restart the daemon after")
    print("changing the code:  stop, then start.")
    # Only after a change: merely displaying the code leaves the daemon current.
    if (args.new or code) and read_pid():
        print("\nNote: a daemon is running with the old code; restart it now.")
    return 0


# ---------------------------------------------------------------------------
# manual send
# ---------------------------------------------------------------------------


def cmd_permissions(args) -> int:
    """Report and request the macOS permissions that input sharing needs.

    The subtlety this command exists to handle: macOS attributes a permission to
    the application that asks for it. Asking from a terminal grants the terminal,
    which does nothing for the background daemon. So by default this re-runs
    itself through ~/Applications/MacWinShare.app, and the grant lands on the app
    the login item actually launches.
    """
    if current_platform() != "macos":
        print("Accessibility and Input Monitoring are macOS concepts.")
        print("Nothing to grant on this platform.")
        return 0

    from .autostart import app_bundle_path
    from .inputshare.controller import permission_report, request_permissions

    bundle = app_bundle_path()
    launcher = bundle / "Contents" / "MacOS" / "MacWinShare"
    native_bundle = launcher.exists() and (bundle / "Contents" / "pyvenv.cfg").exists()

    if not args.here and native_bundle:
        import subprocess as sp

        print(f"Asking as {bundle.name}, so the grant lands on the right app...")
        result = sp.run(
            [
                str(launcher),
                str(Path(__file__).resolve().parent.parent / "run.py"),
                "permissions",
                "--here",
            ]
        )
        print()
        print("If a dialog appeared, allow it, then restart the daemon:")
        print("  mws stop && mws start")
        return result.returncode

    if not args.here and not native_bundle:
        print("No app bundle to ask from yet. Create one first:")
        print("  mws autostart install")
        print()
        print("Falling back to asking as this process (grants your terminal only).")

    ok, detail = permission_report()
    print(detail)
    if ok:
        return 0
    request_permissions()
    print()
    print("Prompts requested. If none appeared, macOS may already have a stale")
    print("entry: remove MacWinShare from both lists in System Settings >")
    print("Privacy & Security, then run this again.")
    return 1


def cmd_peers(args) -> int:
    """Report which other machines are visible on the network, and why not.

    This is the command for "the bridge is not working". It separates the three
    failures that otherwise look identical from the outside:

      nothing heard        the other machine is off, on another network, or
                           blocked by a firewall or AP isolation
      heard, undecryptable the other machine is there but its pairing code
                           differs, so both sides ignore each other
      heard and decrypted  discovery is fine; if syncing still fails the
                           problem is the TCP port, not discovery
    """
    import threading

    from .crypto import derive_key, open_sealed
    from .discovery import BEACON_MAGIC, _local_addresses

    cfg = load_config()
    key = derive_key(cfg.secret)
    own = set(_local_addresses())
    seconds = max(args.wait, 1.0)

    good: dict[str, dict] = {}
    mismatched: set[str] = set()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    try:
        # SO_REUSEPORT lets us listen alongside the running daemon.
        sock.bind(("", cfg.udp_port))
    except OSError as exc:
        print(f"cannot listen on UDP {cfg.udp_port}: {exc}")
        return 1
    sock.settimeout(0.5)

    print(f"Listening {seconds:.0f}s for other MacWinShare machines...")
    print(f"  this device: {cfg.device_name}  fingerprint {fingerprint(cfg.secret)}")

    stop = threading.Event()

    def listen():
        while not stop.is_set():
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            host = addr[0]
            if host in own or not data.startswith(BEACON_MAGIC):
                continue
            try:
                info = json.loads(
                    open_sealed(key, data[len(BEACON_MAGIC) :], aad=BEACON_MAGIC)
                )
                good[host] = info
            except Exception:
                mismatched.add(host)

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    time.sleep(seconds)
    stop.set()
    t.join(timeout=2)
    sock.close()

    print()
    if good:
        print("Found:")
        for host, info in sorted(good.items()):
            port = int(info.get("port") or cfg.tcp_port)
            name = info.get("name") or host
            plat = info.get("platform") or "unknown"
            probe = socket.socket()
            probe.settimeout(2.0)
            try:
                probe.connect((host, port))
                reach = f"TCP {port} reachable"
            except OSError as exc:
                reach = f"TCP {port} UNREACHABLE ({exc.strerror or exc}) - firewall?"
            finally:
                probe.close()
            print(f"  {name} [{host}] ({plat}) - {reach}")

    if mismatched:
        print("Different pairing code (cannot be decrypted, so both sides ignore it):")
        for host in sorted(mismatched):
            print(f"  {host}")
        print()
        print("  Fix: run 'pair' on this device to see its code, then set the same")
        print("  code on that machine and restart both daemons.")

    if not good and not mismatched:
        print("No other MacWinShare machines heard.")
        print()
        print("  Check, in this order:")
        print("   1. Is the daemon running there?          status")
        print("   2. Same network? Compare the subnet with this device's address.")
        print("   3. Firewall: on Windows allow it on Private networks; on macOS")
        print("      allow incoming connections.")
        print("   4. Guest and corporate Wi-Fi often block device-to-device")
        print("      traffic entirely (client or AP isolation). A phone hotspot")
        print("      is the quickest way to rule that out.")
        print("   5. If broadcast is blocked but the machines can reach each")
        print("      other, set peers directly:")
        print("        config --set peers=192.168.1.42")
        return 1

    return 0


def cmd_send(args) -> int:
    from .node import Node, resolve_paths

    cfg = load_config()
    setup_logging(verbose=args.verbose, to_stderr=True)

    if not crypto_available():
        print(
            "The 'cryptography' package is required.\n"
            f"  {sys.executable} -m pip install cryptography",
            file=sys.stderr,
        )
        return 2

    if args.text is not None:
        item = ClipItem.of_text(args.text)
    elif args.paths:
        try:
            item = ClipItem.of_files(resolve_paths(args.paths))
        except FileNotFoundError as exc:
            print(f"No such file: {exc}", file=sys.stderr)
            return 1
    else:
        try:
            current = get_backend().read()
        except Exception as exc:
            print(f"Could not read the clipboard: {exc}", file=sys.stderr)
            return 1
        if current is None or current.is_empty():
            print("The clipboard is empty.", file=sys.stderr)
            return 1
        item = current

    if read_pid():
        print(
            "A daemon is already running; it will pick up clipboard changes on its own.\n"
            "Sending an extra copy now anyway.",
            file=sys.stderr,
        )
        # Use a distinct port so we do not collide with the running daemon.
        cfg = Config(**{**asdict(cfg), "tcp_port": cfg.tcp_port + 1})

    node = Node(cfg)
    count = node.send_once(item, wait=args.wait)
    if count:
        print(f"Sent {item.describe()} to {count} device(s).")
        return 0
    print("No paired devices were reachable.", file=sys.stderr)
    return 1


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

_SETTABLE = {
    "device_name": str,
    "tcp_port": int,
    "udp_port": int,
    "sync_text": _bool,
    "sync_images": _bool,
    "sync_files": _bool,
    "send_enabled": _bool,
    "receive_enabled": _bool,
    "clipboard_paused": _bool,
    "poll_interval": float,
    "max_payload_mb": int,
    "input_share_enabled": _bool,
    "input_accept": _bool,
    "input_edge_push": float,
    "input_corner_margin": float,
    "input_gesture_gap": float,
    "input_pointer_speed": float,
    "input_normalise_keys": _bool,
    "input_scroll_speed": float,
    "input_zoom_speed": float,
    "verbose": _bool,
}


def cmd_config(args) -> int:
    cfg = load_config()

    if args.set:
        changed = []
        for pair in args.set:
            key, _, raw = pair.partition("=")
            key = key.strip()
            if key in ("peers", "allow_networks"):
                value = [v.strip() for v in raw.split(",") if v.strip()]
            elif key in _SETTABLE:
                try:
                    value = _SETTABLE[key](raw)
                except ValueError as exc:
                    print(f"{key}: {exc}", file=sys.stderr)
                    return 1
            elif key == "secret":
                print("Use 'pair' to change the pairing code.", file=sys.stderr)
                return 1
            else:
                print(f"Unknown setting {key!r}.", file=sys.stderr)
                print(f"Settable: {', '.join(sorted(_SETTABLE))}, peers, allow_networks")
                return 1
            setattr(cfg, key, value)
            changed.append(f"{key} = {value!r}")
        save_config(cfg)
        for line in changed:
            print(f"set {line}")
        if read_pid():
            print("Restart the daemon for changes to take effect: stop, then start.")
        return 0

    data = asdict(cfg)
    data["secret"] = "(hidden - use 'pair' to see it)"
    if args.get:
        if args.get not in data:
            print(f"Unknown setting {args.get!r}.", file=sys.stderr)
            return 1
        print(data[args.get])
        return 0
    print(json.dumps(data, indent=2, sort_keys=True))
    print(f"\n# {config_path()}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# autostart
# ---------------------------------------------------------------------------


def cmd_autostart(args) -> int:
    from . import autostart

    if args.action == "install":
        try:
            target = autostart.install()
        except Exception as exc:
            print(f"Could not install autostart: {exc}", file=sys.stderr)
            return 1
        print(f"Autostart installed: {target}")
        if current_platform() == "macos":
            print("launchd will keep the daemon running and restart it if it exits.")
        else:
            print("It will start at your next login. Start it now with: start")
        return 0

    if args.action == "uninstall":
        removed = autostart.uninstall()
        print("Autostart removed." if removed else "Autostart was not installed.")
        return 0

    print(autostart.describe())
    return 0


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def _check_port(kind: int, port: int) -> str:
    sock = socket.socket(socket.AF_INET, kind)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("", port))
        return "free"
    except OSError as exc:
        return f"in use ({exc.strerror or exc})"
    finally:
        sock.close()


def cmd_doctor(args) -> int:
    from . import imageutil

    cfg = load_config()
    setup_logging(verbose=False, to_stderr=False)
    problems = 0

    def report(label: str, ok: bool, detail: str = "") -> None:
        nonlocal problems
        mark = "ok  " if ok else "FAIL"
        if not ok:
            problems += 1
        print(f"  [{mark}] {label}{': ' + detail if detail else ''}")

    print(f"{BANNER} - diagnostics\n")
    print(f"  python {sys.version.split()[0]} on {current_platform()}")
    print(f"  config {config_path()}\n")

    report("cryptography installed", crypto_available(), "" if crypto_available() else
           f"run: {sys.executable} -m pip install cryptography")

    try:
        backend = get_backend()
        report("clipboard backend", True, backend.name)
    except Exception as exc:
        report("clipboard backend", False, str(exc))
        backend = None

    if backend is not None:
        try:
            backend.change_counter()
            report("clipboard change counter", True)
        except Exception as exc:
            report("clipboard change counter", False, str(exc))
        try:
            item = backend.read()
            report(
                "clipboard read", True, item.describe() if item else "clipboard is empty"
            )
        except Exception as exc:
            report("clipboard read", False, str(exc))

    if backend is not None and backend.name == "macos-textonly":
        print("  [warn] images and files need PyObjC:")
        print(f"         {sys.executable} -m pip install pyobjc-framework-Cocoa")

    if cfg.input_share_enabled and current_platform() == "macos":
        from .inputshare.controller import permission_report

        granted, detail = permission_report()
        # macOS grants Accessibility and Input Monitoring per application, so
        # what this command can see is only what *this* process was granted -
        # usually inherited from the terminal. The background daemon is a
        # different application and is judged separately, which is a genuinely
        # confusing trap: doctor can say yes while the daemon says no.
        report("input sharing permissions, for this command", granted,
               "" if granted else "see below")
        if not granted:
            for line in detail.splitlines():
                print(f"         {line.strip()}")
        print("         macOS grants this per app. The background daemon runs from")
        print("         ~/Applications/MacWinShare.app and needs its own grant;")
        print("         see what it decided with:  mws log -n 20")
    elif current_platform() == "macos":
        print("  [ok  ] input sharing: off (config --set input_share_enabled=true)")

    if current_platform() == "linux":
        session = os.environ.get("XDG_SESSION_TYPE") or (
            "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"
        )
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "unknown")
        print(f"  [ok  ] session: {session} ({desktop})")
        tools = [t for t in ("wl-copy", "wl-paste", "xclip", "xsel") if shutil.which(t)]
        report(
            "clipboard helper installed",
            bool(tools),
            ", ".join(tools) if tools else "install wl-clipboard (Wayland) or xclip (X11)",
        )
        if backend is not None and backend.name.endswith("xsel"):
            print("  [warn] xsel carries text only - install xclip for images and files")
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            print("  [warn] no DISPLAY or WAYLAND_DISPLAY: the clipboard is unreachable")
            print("         from this shell. A login-started daemon inherits these;")
            print("         over plain SSH it will not.")

    # Image pipeline: 2x2 RGBA -> PNG -> (Windows) DIB -> PNG.
    try:
        png = imageutil.rgba_to_png(2, 2, bytes([255, 0, 0, 255] * 4))
        w, h, rgba = imageutil.png_to_rgba(png)
        ok = (w, h) == (2, 2) and rgba[:3] == bytes([255, 0, 0])
        dib = imageutil.png_to_dib24(png)
        back = imageutil.dib_to_png(dib)
        w2, h2, _ = imageutil.png_to_rgba(back)
        ok = ok and (w2, h2) == (2, 2)
        via = "Pillow" if imageutil._pillow() else "built-in codec"
        report("image conversion", ok, via)
    except Exception as exc:
        report("image conversion", False, str(exc))

    tcp_state = _check_port(socket.SOCK_STREAM, cfg.tcp_port)
    running = read_pid()
    # Our own daemon holding the port is the expected, healthy case.
    report(
        f"tcp port {cfg.tcp_port}",
        tcp_state == "free" or bool(running),
        tcp_state if not running else "held by our daemon",
    )
    udp_state = _check_port(socket.SOCK_DGRAM, cfg.udp_port)
    report(f"udp port {cfg.udp_port}", udp_state == "free" or bool(running), udp_state)

    try:
        target = received_dir()
        probe = target / ".macwinshare-write-test"
        probe.write_bytes(b"ok")
        probe.unlink()
        report("received folder writable", True, str(target))
    except Exception as exc:
        report("received folder writable", False, str(exc))

    print(f"\n  pairing fingerprint: {fingerprint(cfg.secret)}")
    print("  The other device must show exactly this fingerprint.")
    print(f"\n{'All checks passed.' if not problems else f'{problems} problem(s) found.'}")
    return 0 if not problems else 1


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------


def cmd_primary(args) -> int:
    """Show or switch which device in the workspace is the Primary controller."""
    cfg = load_config()
    if not args.device:
        cur = cfg.primary_device or cfg.device_id
        who = f"{cfg.device_name} (this device)" if cur == cfg.device_id else cur
        print(f"Primary device: {who}")
        print(f"Input sharing:  {'on (controlling)' if cfg.input_share_enabled else 'off (controlled/secondary)'}")
        return 0
    target = args.device.strip()
    req_path = home_dir() / "requests.json"
    patch = {"primary_device": target}
    if target in ("self", "me", "local", cfg.device_id, cfg.device_name):
        cfg.primary_device = cfg.device_id
        cfg.input_share_enabled = True
        patch["primary_device"] = "self"
    else:
        cfg.primary_device = target
        cfg.input_share_enabled = False
        cfg.input_accept = True
    save_config(cfg)
    try:
        existing = json.loads(req_path.read_text(encoding="utf-8")) if req_path.exists() else {}
        if not isinstance(existing, dict):
            existing = {}
    except Exception:
        existing = {}
    existing.update(patch)
    tmp = req_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(existing), encoding="utf-8")
    os.replace(tmp, req_path)
    print(f"Primary device set to: {cfg.device_name if cfg.primary_device == cfg.device_id else cfg.primary_device}")
    return 0


def cmd_displays(args) -> int:
    """List local monitors or pick which monitor triggers edge crossing."""
    from .inputshare.displays import list_displays

    cfg = load_config()
    items = list_displays()
    if args.display_id:
        chosen = "" if args.display_id.strip().lower() in ("default", "primary", "auto") else args.display_id.strip()
        cfg.input_display = chosen
        save_config(cfg)
        req_path = home_dir() / "requests.json"
        try:
            existing = json.loads(req_path.read_text(encoding="utf-8")) if req_path.exists() else {}
            if not isinstance(existing, dict):
                existing = {}
        except Exception:
            existing = {}
        existing["input_display"] = chosen
        tmp = req_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(existing), encoding="utf-8")
        os.replace(tmp, req_path)
        print(f"Primary monitor set to: {chosen or 'OS primary display'}")
        return 0
    if not items:
        print("No local displays reported.")
        return 0
    selected = cfg.input_display
    for d in items:
        mark = "*" if (selected and d.id == selected) or (not selected and d.primary) else " "
        prim = " [OS primary]" if d.primary else ""
        print(f"  {mark} {d.id:18s} {d.name} ({d.width}x{d.height} at {d.x},{d.y}){prim}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="macwinshare",
        description=(
            "Share clipboard text, images and files between macOS, Windows and Linux."
        ),
    )
    p.add_argument("--version", action="version", version=BANNER)
    sub = p.add_subparsers(dest="command")

    start = sub.add_parser("start", help="run the sync daemon")
    start.add_argument("-q", "--quiet", action="store_true", help="no console output")
    start.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    start.add_argument(
        "--allow-multiple", action="store_true", help="start even if one is running"
    )
    start.set_defaults(func=cmd_start)

    stop = sub.add_parser("stop", help="stop the running daemon")
    stop.set_defaults(func=cmd_stop)

    status = sub.add_parser("status", help="show state, settings and recent transfers")
    status.set_defaults(func=cmd_status)

    logs = sub.add_parser("log", help="print the tail of the log")
    logs.add_argument("-n", "--lines", type=int, default=40)
    logs.set_defaults(func=cmd_log)

    pair = sub.add_parser("pair", help="show or set the shared pairing code")
    pair.add_argument("code", nargs="?", help="pairing code from the other device")
    pair.add_argument("--new", action="store_true", help="generate a fresh code")
    pair.add_argument(
        "--from-file",
        metavar="PATH",
        help="read the code from a file and delete it (keeps it off the command line)",
    )
    pair.set_defaults(func=cmd_pair)

    send = sub.add_parser("send", help="send files, text, or the current clipboard once")
    send.add_argument("paths", nargs="*", help="files or folders to send")
    send.add_argument("--text", help="send this text instead of files")
    send.add_argument("--wait", type=float, default=6.0, help="seconds to find peers")
    send.add_argument("-v", "--verbose", action="store_true")
    send.set_defaults(func=cmd_send)

    conf = sub.add_parser("config", help="view or change settings")
    conf.add_argument("--set", action="append", metavar="KEY=VALUE")
    conf.add_argument("--get", metavar="KEY")
    conf.set_defaults(func=cmd_config)

    auto = sub.add_parser("autostart", help="run automatically at login")
    auto.add_argument(
        "action", nargs="?", default="status", choices=["install", "uninstall", "status"]
    )
    auto.set_defaults(func=cmd_autostart)

    doctor = sub.add_parser("doctor", help="check the setup on this device")
    doctor.set_defaults(func=cmd_doctor)

    perms = sub.add_parser(
        "permissions", help="grant macOS the access input sharing needs"
    )
    perms.add_argument(
        "--here",
        action="store_true",
        help="ask as this process instead of via the app bundle",
    )
    perms.set_defaults(func=cmd_permissions)

    peers = sub.add_parser("peers", help="list other machines visible on the network")
    peers.add_argument(
        "--wait", type=float, default=12.0, help="seconds to listen (default 12)"
    )
    peers.set_defaults(func=cmd_peers)

    primary = sub.add_parser(
        "primary", help="show or choose which device in the workspace is Primary"
    )
    primary.add_argument(
        "device",
        nargs="?",
        help="device id, device name, or 'self' to make this machine Primary",
    )
    primary.set_defaults(func=cmd_primary)

    disps = sub.add_parser(
        "displays", help="list local monitors or pick the primary input monitor"
    )
    disps.add_argument(
        "display_id",
        nargs="?",
        help="monitor id (or 'primary' for the OS default display)",
    )
    disps.set_defaults(func=cmd_displays)

    from .fleet.cli import add_fleet_parser

    add_fleet_parser(sub)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
