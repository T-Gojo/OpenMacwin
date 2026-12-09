"""Zero-dependency MCP (Model Context Protocol) stdio server for MacWinShare Fleet.

Exposes every enrolled device (Windows, Linux, macOS) and any available NVIDIA
GPUs to AI coding agents (Antigravity, Claude Code, Codex, Gemini CLI, Cursor).

Run via:
    ./mws fleet mcp
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .. import __version__
from .enroll import build_package
from .info import collect, format_report, summarize
from .ops import (
    FleetError,
    connect,
    desktop,
    gpu_status,
    pick_gpu,
    prepare_gpu_command,
    pull,
    push,
    read_remote_file,
    set_mode,
)
from .sshx import probe, remote_command_line, resolve, run_capture, run_script
from .store import Device, Registry

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "fleet_list_devices",
        "description": (
            "List all devices enrolled in MacWinShare Fleet, including their OS, live reachability, "
            "IP address, control mode ('one-way' or 'bidirectional'), admin status, CPU/RAM summary, "
            "and detected GPUs."
        ),
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe_live": {
                    "type": "boolean",
                    "description": "Probe live reachability on the network (default true).",
                    "default": True,
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_device_info",
        "description": (
            "Collect a live hardware, OS, storage, network, tool, and NVIDIA GPU report from an "
            "enrolled device (or omit 'device' to inspect all reachable devices)."
        ),
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device name (e.g. 'gaming-pc'). Omit or pass 'all' for all devices.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_gpu_status",
        "description": (
            "Query live NVIDIA GPU telemetry (VRAM total/used/free, GPU utilization %, temperature C) "
            "across one or all enrolled devices, and identify the best GPU currently available."
        ),
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Optional device name to restrict GPU query to one machine.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_run",
        "description": (
            "Execute a shell command (PowerShell on Windows, sh on Linux/macOS) on an enrolled device "
            "with elevated/admin privileges configured during one-time setup."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "command": {"type": "string", "description": "Command or script snippet to run."},
                "cwd": {"type": "string", "description": "Optional remote working directory."},
                "sudo": {
                    "type": "boolean",
                    "description": "Run via passwordless sudo -n on Linux/macOS (Windows SSH is already elevated).",
                    "default": False,
                },
                "timeout": {
                    "type": "number",
                    "description": "Timeout in seconds (default 120).",
                    "default": 120,
                },
            },
            "required": ["device", "command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_desktop_run",
        "description": (
            "Run a command inside the device's signed-in interactive desktop session (elevated on Windows "
            "via \\MWSFleet\\Session). Use for GUI apps, browsers, DirectX/Vulkan/OptiX GPU tasks, or "
            "tools that read the user's desktop credential store."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "command": {"type": "string", "description": "Command to run on the desktop."},
                "cwd": {"type": "string", "description": "Optional remote working directory."},
                "wait": {
                    "type": "boolean",
                    "description": "Wait for completion and return output (default true; false launches detached).",
                    "default": True,
                },
                "timeout": {
                    "type": "number",
                    "description": "Timeout in seconds when wait=true (default 300).",
                    "default": 300,
                },
            },
            "required": ["device", "command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_gpu_run",
        "description": (
            "Run a GPU compute or rendering command on an NVIDIA GPU in the fleet. If 'device' is omitted, "
            "automatically selects the reachable fleet device and GPU index with the most free VRAM. "
            "Optionally pushes local files before running and pulls output files back afterwards."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command to execute with CUDA_VISIBLE_DEVICES set."},
                "device": {"type": "string", "description": "Optional target device name (auto-picked if omitted)."},
                "gpu_index": {"type": "integer", "description": "Optional GPU index (auto-picked if omitted)."},
                "cwd": {"type": "string", "description": "Optional remote working directory."},
                "push_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional local Mac files/folders to push to 'cwd' (or ~/MWSFleet) first.",
                },
                "pull_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional remote output files/folders to pull back after execution.",
                },
                "pull_dest": {
                    "type": "string",
                    "description": "Local Mac directory for pulled outputs (default '.').",
                },
                "desktop_session": {
                    "type": "boolean",
                    "description": "Run in the interactive desktop session (needed for GUI/DirectX/Vulkan apps).",
                    "default": False,
                },
                "timeout": {"type": "number", "description": "Timeout in seconds (default 600).", "default": 600},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_push_files",
        "description": (
            "Compress and stream local Mac files or folders to an enrolled device in one shot "
            "(skips node_modules, .venv, __pycache__, target, .gradle, .next unless include_all=true)."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Local Mac file or directory paths to transfer.",
                },
                "dest": {
                    "type": "string",
                    "description": "Remote destination directory (defaults to ~/MWSFleet).",
                },
                "include_all": {
                    "type": "boolean",
                    "description": "Include build/dependency caches like node_modules and .venv (default false).",
                    "default": False,
                },
            },
            "required": ["device", "paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_pull_files",
        "description": "Compress and stream files or folders from an enrolled device back onto this Mac.",
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "remote_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Remote file or directory paths on the device.",
                },
                "dest": {
                    "type": "string",
                    "description": "Local Mac directory to extract into (default '.').",
                },
            },
            "required": ["device", "remote_paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_read_file",
        "description": "Read lines from a text file on an enrolled device.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "path": {"type": "string", "description": "Remote file path."},
                "start_line": {"type": "integer", "description": "1-based start line (default 1).", "default": 1},
                "max_lines": {"type": "integer", "description": "Max lines to read (default 200).", "default": 200},
            },
            "required": ["device", "path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_set_mode",
        "description": (
            "Switch an enrolled device between 'one-way' (only this Mac controls the device) and "
            "'bidirectional' (the device can also SSH back into this Mac via `mac` / `ssh mac`)."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Enrolled device name."},
                "mode": {
                    "type": "string",
                    "enum": ["one-way", "bidirectional"],
                    "description": "Desired control direction.",
                },
            },
            "required": ["device", "mode"],
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_build_package",
        "description": (
            "Build an installable MacWinShare-Fleet-Package.zip that can be installed on new Windows, "
            "Linux, or macOS devices for one-time admin setup."
        ),
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["ask", "one-way", "bidirectional"],
                    "description": "'ask' (default) lets the user choose on the device during install.",
                    "default": "ask",
                },
                "name": {
                    "type": "string",
                    "description": "Optional preset device name ('auto' lets each device name itself).",
                    "default": "auto",
                },
                "output": {
                    "type": "string",
                    "description": "Optional output path for the .zip package.",
                },
            },
            "additionalProperties": False,
        },
    },
]


def _wrap_cwd(dev: Device, command: str, cwd: str) -> str:
    if not cwd:
        return command
    if dev.is_windows:
        from .sshx import ps_quote
        return f"Set-Location -LiteralPath {ps_quote(cwd)}; {command}"
    from .sshx import sh_quote
    return f"cd {sh_quote(cwd)} && {command}"


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    reg = Registry.load()

    if name == "fleet_list_devices":
        probe_live = bool(args.get("probe_live", True))
        rows = []
        for d in sorted(reg.devices.values(), key=lambda x: x.name):
            host = resolve(d, reg, scan=False) if probe_live else (d.host or "")
            online = bool(host) if probe_live else (bool(d.host) and probe(d.host, d.port, 0.8))
            row = asdict(d)
            row["online"] = online
            row["active_host"] = host or d.host
            rows.append(row)
        return {"devices": rows, "count": len(rows)}

    if name == "fleet_device_info":
        target = (args.get("device") or "all").strip()
        devs = list(reg.devices.values()) if target in ("", "all") else [reg.get(target)]
        if not devs:
            raise FleetError("no devices enrolled yet; build a package with fleet_build_package or `mws fleet package`")
        reports = {}
        formatted = []
        for d in devs:
            host = resolve(d, reg, scan=(len(devs) == 1))
            if not host:
                reports[d.name] = {"online": False, "last_host": d.host}
                continue
            rep = collect(d, host)
            d.summary = summarize(rep)
            reports[d.name] = rep
            formatted.append(format_report(d.name, rep))
        reg.save()
        return {"reports": reports, "formatted": "\n\n".join(formatted)}

    if name == "fleet_gpu_status":
        target = (args.get("device") or "").strip()
        devs = [reg.get(target)] if target else list(reg.devices.values())
        all_gpus: list[dict] = []
        def check(d: Device) -> list[dict]:
            h = resolve(d, reg, scan=False)
            return gpu_status(d, h) if h else []
        if devs:
            with ThreadPoolExecutor(max_workers=min(8, len(devs))) as pool:
                for g in pool.map(check, devs):
                    all_gpus.extend(g)
        best = pick_gpu(all_gpus)
        return {"gpus": all_gpus, "recommended": best}

    if name == "fleet_run":
        dev, host = connect(reg, args["device"])
        timeout = float(args.get("timeout", 120))
        cmd = _wrap_cwd(dev, args["command"], args.get("cwd") or "")
        if dev.is_adb:
            from .android_adb import adb_shell
            res = adb_shell(host, cmd, timeout=timeout)
        elif dev.is_windows:
            res = run_script(dev, cmd, host, timeout=timeout) if "\n" in cmd or len(cmd) > 1500 else run_capture(dev, cmd, host, timeout=timeout)
        elif args.get("sudo"):
            res = run_capture(dev, remote_command_line(dev, cmd, sudo=True), host, timeout=timeout)
        else:
            res = run_script(dev, cmd, host, timeout=timeout) if "\n" in cmd else run_capture(dev, cmd, host, timeout=timeout)
        return {"device": dev.name, "exit_code": res.rc, "ok": res.ok, "stdout": res.out, "stderr": res.err}

    if name == "fleet_desktop_run":
        dev, host = connect(reg, args["device"])
        cmd = _wrap_cwd(dev, args["command"], args.get("cwd") or "")
        res = desktop(
            dev,
            host,
            cmd,
            wait=bool(args.get("wait", True)),
            timeout=float(args.get("timeout", 300)),
        )
        return {"device": dev.name, "exit_code": res.rc, "ok": res.ok, "stdout": res.out, "stderr": res.err}

    if name == "fleet_gpu_run":
        dev_name = (args.get("device") or "").strip()
        gpu_idx = args.get("gpu_index")
        if dev_name:
            dev, host = connect(reg, dev_name)
            if gpu_idx is None:
                gpus = gpu_status(dev, host)
                best = pick_gpu(gpus)
                gpu_idx = best["index"] if best else 0
        else:
            all_gpus = []
            reachable: dict[str, tuple[Device, str]] = {}
            for d in reg.devices.values():
                h = resolve(d, reg, scan=False)
                if h:
                    reachable[d.name] = (d, h)
                    all_gpus.extend(gpu_status(d, h))
            best = pick_gpu(all_gpus)
            if not best:
                raise FleetError("no reachable device with an NVIDIA GPU was found in the fleet")
            dev, host = reachable[best["device"]]
            gpu_idx = best["index"] if gpu_idx is None else gpu_idx

        cwd = args.get("cwd") or ""
        push_paths = args.get("push_paths") or []
        if push_paths:
            dest = cwd or "MWSFleet"
            rc = push(dev, host, push_paths, dest=dest)
            if rc != 0:
                raise FleetError(f"pushing files to {dev.name} failed (exit {rc})")
            if not cwd and len(push_paths) == 1 and Path(push_paths[0]).expanduser().is_dir():
                sep = "\\" if dev.is_windows else "/"
                cwd = f"MWSFleet{sep}{Path(push_paths[0]).expanduser().resolve().name}"

        full_cmd = prepare_gpu_command(dev, args["command"], gpu_idx, cwd=cwd)
        timeout = float(args.get("timeout", 600))
        if args.get("desktop_session"):
            res = desktop(dev, host, full_cmd, wait=True, timeout=timeout)
        else:
            res = run_script(dev, full_cmd, host, timeout=timeout)

        pulled = []
        pull_paths = args.get("pull_paths") or []
        if pull_paths and res.ok:
            pdest = args.get("pull_dest") or "."
            prc = pull(dev, host, pull_paths, dest=pdest)
            if prc != 0:
                raise FleetError(f"command succeeded, but pulling outputs failed (exit {prc})")
            pulled = pull_paths

        return {
            "device": dev.name,
            "gpu_index": gpu_idx,
            "cwd": cwd,
            "exit_code": res.rc,
            "ok": res.ok,
            "stdout": res.out,
            "stderr": res.err,
            "pulled": pulled,
        }

    if name == "fleet_push_files":
        dev, host = connect(reg, args["device"])
        dest = args.get("dest") or "MWSFleet"
        rc = push(dev, host, list(args["paths"]), dest=dest, include_all=bool(args.get("include_all", False)))
        if rc != 0:
            raise FleetError(f"push failed with exit code {rc}")
        return {"device": dev.name, "dest": dest, "paths": args["paths"], "ok": True}

    if name == "fleet_pull_files":
        dev, host = connect(reg, args["device"])
        dest = args.get("dest") or "."
        rc = pull(dev, host, list(args["remote_paths"]), dest=dest)
        if rc != 0:
            raise FleetError(f"pull failed with exit code {rc}")
        return {"device": dev.name, "dest": str(Path(dest).expanduser().resolve()), "remote_paths": args["remote_paths"], "ok": True}

    if name == "fleet_read_file":
        dev, host = connect(reg, args["device"])
        text = read_remote_file(
            dev,
            host,
            args["path"],
            start_line=int(args.get("start_line", 1)),
            max_lines=int(args.get("max_lines", 200)),
        )
        return {"device": dev.name, "path": args["path"], "content": text}

    if name == "fleet_set_mode":
        dev, host = connect(reg, args["device"])
        logs: list[str] = []
        set_mode(reg, dev, args["mode"], host=host, log=logs.append)
        return {"device": dev.name, "mode": dev.mode, "messages": [m.strip() for m in logs]}

    if name == "fleet_build_package":
        logs = []
        zip_path, doc = build_package(
            reg,
            output=args.get("output"),
            name=args.get("name") or "auto",
            mode=args.get("mode") or "ask",
        )
        return {
            "package_path": str(zip_path),
            "mode": doc["mode"],
            "name": doc["name"],
            "reusable": doc["reusable"],
        }

    raise KeyError(f"unknown tool: {name}")


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and expect no reply
    if msg_id is None:
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        client_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return ok({
            "protocolVersion": client_ver,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "mws-fleet", "version": __version__},
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "resources/list":
        return ok({"resources": []})
    if method == "prompts/list":
        return ok({"prompts": []})
    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            data = call_tool(tname, targs)
            text = json.dumps(data, indent=2)
            return ok({"content": [{"type": "text", "text": text}], "isError": False})
        except (FleetError, KeyError, ValueError) as exc:
            return ok({"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True})
        except Exception as exc:  # pragma: no cover - defensive boundary
            return ok({"content": [{"type": "text", "text": f"Unexpected error: {exc}"}], "isError": True})
    return err(-32601, f"method not found: {method}")


def serve_stdio() -> int:
    """Serve MCP over stdin/stdout (supports both newline JSON and Content-Length framing)."""
    inp = sys.stdin.buffer
    out = sys.stdout.buffer

    while True:
        line = inp.readline()
        if not line:
            return 0
        stripped = line.strip()
        if not stripped:
            continue
        framed = False
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = inp.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            raw = inp.read(length)
        else:
            raw = stripped

        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue

        reply = handle_rpc(msg)
        if reply is None:
            continue
        payload = json.dumps(reply, separators=(",", ":")).encode("utf-8")
        if framed:
            out.write(f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
        else:
            out.write(payload + b"\n")
        out.flush()
