"""System reports: collect them from a device and print them nicely."""

from __future__ import annotations

import json
import time

from . import device_script
from .sshx import Result, run_script
from .store import Device


def _num(v: str):
    v = (v or "").strip()
    if not v or v in ("[N/A]", "N/A", "[Not Supported]"):
        return None
    try:
        f = float(v)
    except ValueError:
        return None
    return int(f) if f.is_integer() else round(f, 1)


def parse_unix_report(text: str) -> dict:
    """Turn info-unix.sh's tab-separated records into the Windows JSON shape."""
    r: dict = {"os": {}, "host": {}, "cpu": {}, "mem": {}, "disks": [], "gpus": [],
               "nvidia": None, "battery": None, "net": [], "top": [], "tools": {}}
    nv_gpus, nv_procs, nv = [], [], {}
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) < 2:
            continue
        sec = f[0]
        if sec in ("os", "host", "cpu", "mem") and len(f) >= 3:
            key, val = f[1], f[2]
            numeric = key.endswith(("_s", "_mb", "_pct")) or key in ("cores", "threads")
            r[sec][key] = _num(val) if numeric else val
        elif sec == "disk" and len(f) >= 5:
            r["disks"].append({"mount": f[1], "fs": f[2] or None,
                               "total_gb": _num(f[3]), "free_gb": _num(f[4])})
        elif sec == "gpu" and len(f) >= 3:
            r["gpus"].append({"name": f[1], "vendor": f[2],
                              "driver": (f[3] if len(f) > 3 else "") or None,
                              "vram_mb": _num(f[4]) if len(f) > 4 else None})
        elif sec == "battery" and len(f) >= 3:
            r["battery"] = {"pct": _num(f[1]), "charging": f[2] == "true"}
        elif sec == "net" and len(f) >= 3:
            r["net"].append({"name": f[1], "ipv4": f[2], "mac": (f[3] if len(f) > 3 else "") or None})
        elif sec == "top" and len(f) >= 5:
            r["top"].append({"name": f[1], "pid": _num(f[2]), "cpu_pct": _num(f[3]), "mem_mb": _num(f[4])})
        elif sec == "tool" and len(f) >= 3:
            r["tools"][f[1]] = f[2]
        elif sec == "nv" and len(f) >= 3:
            nv[f[1]] = f[2] or None
        elif sec == "nvgpu" and len(f) >= 11:
            nv_gpus.append({
                "index": _num(f[1]), "name": f[2], "uuid": f[3], "driver": f[4],
                "mem_total_mb": _num(f[5]), "mem_used_mb": _num(f[6]), "util_pct": _num(f[7]),
                "temp_c": _num(f[8]), "power_w": _num(f[9]), "power_limit_w": _num(f[10]),
            })
        elif sec == "nvproc" and len(f) >= 5:
            nv_procs.append({"gpu_uuid": f[1], "pid": _num(f[2]), "name": f[3], "mem_mb": _num(f[4])})
    if nv or nv_gpus:
        r["nvidia"] = {"smi": nv.get("smi"), "cuda": nv.get("cuda"), "gpus": nv_gpus, "procs": nv_procs}
    return r


def collect(dev: Device, host: str | None = None, timeout: float = 90) -> dict:
    """Run the report script on the device. Raises RuntimeError on failure."""
    if dev.is_adb:
        from .android_adb import collect_android_report
        return collect_android_report(dev, host)
    if dev.is_windows:
        res = run_script(dev, device_script("info-windows.ps1"), host, timeout=timeout)
        _check(dev, res)
        line = next((ln for ln in reversed(res.out.splitlines()) if ln.startswith("{")), "")
        try:
            report = json.loads(line)
        except ValueError as exc:
            raise RuntimeError(f"{dev.name}: unreadable report: {res.out[:300]!r}") from exc
    else:
        res = run_script(dev, device_script("info-unix.sh"), host, timeout=timeout)
        _check(dev, res)
        report = parse_unix_report(res.out)
    report["collected_at"] = time.time()
    return report


def _check(dev: Device, res: Result) -> None:
    if not res.ok and not res.out.strip():
        raise RuntimeError(f"{dev.name}: {res.err.strip() or 'ssh failed (exit %d)' % res.rc}")


def summarize(report: dict) -> dict:
    """The few fields kept in the registry for `mws fleet list`."""
    cpu, mem, osr = report.get("cpu") or {}, report.get("mem") or {}, report.get("os") or {}
    nv = report.get("nvidia") or {}
    rank = {"nvidia": 0, "amd": 1, "apple": 2, "intel": 3}
    raw_gpus = sorted(
        (g for g in (report.get("gpus") or []) if g.get("name")),
        key=lambda g: rank.get(g.get("vendor") or "", 9),
    )
    gpus = [g.get("name") for g in (nv.get("gpus") or [])] or [g["name"] for g in raw_gpus]
    summary = {
        "os": osr.get("name"), "cpu": cpu.get("name"), "threads": cpu.get("threads"),
        "mem_mb": mem.get("total_mb"), "gpus": gpus, "nvidia": bool(nv.get("gpus")),
        "cuda": nv.get("cuda"), "at": report.get("collected_at"),
    }
    if report.get("battery"):
        summary["battery"] = report["battery"]
    if report.get("screen"):
        summary["screen"] = report["screen"]
    disks = report.get("disks") or []
    if disks and disks[0].get("total_gb") is not None:
        summary["disk_total_gb"] = disks[0].get("total_gb")
        summary["disk_free_gb"] = disks[0].get("free_gb")
    return summary


# ---------------------------------------------------------------------------
# formatting
# ---------------------------------------------------------------------------


def _gb(mb) -> str:
    return "?" if mb is None else f"{mb / 1024:.1f} GB"


def _dur(s) -> str:
    if not s:
        return "?"
    s = int(s)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m"


def bar(pct, width: int = 20) -> str:
    if pct is None:
        return " " * width
    n = max(0, min(width, round(width * float(pct) / 100)))
    return "#" * n + "." * (width - n)


def format_report(name: str, r: dict) -> str:
    osr, host, cpu, mem = r.get("os") or {}, r.get("host") or {}, r.get("cpu") or {}, r.get("mem") or {}
    out = [f"{name}  ({host.get('hostname', '?')})"]
    out.append(f"  OS        {osr.get('name', '?')}  {osr.get('version') or osr.get('build') or ''}".rstrip())
    model = " ".join(x for x in (host.get("manufacturer"), host.get("model")) if x)
    if model:
        out.append(f"  Machine   {model}")
    out.append(f"  Signed in {host.get('user') or 'nobody'}   up {_dur(host.get('uptime_s'))}")
    load = cpu.get("load_pct")
    out.append(f"  CPU       {cpu.get('name', '?')}  ({cpu.get('cores', '?')} cores / {cpu.get('threads', '?')} threads)")
    out.append(f"            [{bar(load)}] {load if load is not None else '?'}%")
    used, total = mem.get("used_mb"), mem.get("total_mb")
    pct = (used / total * 100) if used is not None and total else None
    out.append(f"  Memory    [{bar(pct)}] {_gb(used)} of {_gb(total)}")
    for d in r.get("disks") or []:
        t, f = d.get("total_gb"), d.get("free_gb")
        p = ((t - f) / t * 100) if t and f is not None else None
        out.append(f"  Disk {str(d.get('mount')):<4} [{bar(p)}] {f} GB free of {t} GB")
    nv = r.get("nvidia") or {}
    for g in nv.get("gpus") or []:
        mu, mt = g.get("mem_used_mb"), g.get("mem_total_mb")
        out.append(f"  GPU {g.get('index')}     {g.get('name')}  (NVIDIA, driver {g.get('driver')}, CUDA {nv.get('cuda') or '?'})")
        out.append(f"            util [{bar(g.get('util_pct'))}] {g.get('util_pct')}%   "
                   f"VRAM {_gb(mu)} of {_gb(mt)}   {g.get('temp_c')} C   {g.get('power_w')} W")
    for p in nv.get("procs") or []:
        out.append(f"            pid {p.get('pid')} {p.get('name')} uses {p.get('mem_mb')} MB")
    if not nv.get("gpus"):
        for g in r.get("gpus") or []:
            v = f", {_gb(g['vram_mb'])}" if g.get("vram_mb") else ""
            out.append(f"  GPU       {g.get('name')}  ({g.get('vendor')}{v})")
    b = r.get("battery")
    if b:
        out.append(f"  Battery   {b.get('pct')}%{' charging' if b.get('charging') else ''}")
    for n in r.get("net") or []:
        out.append(f"  Network   {n.get('name')}: {n.get('ipv4')}  {n.get('mac') or ''}".rstrip())
    tools = r.get("tools") or {}
    if tools:
        out.append("  Tools     " + "; ".join(f"{k}: {v}" for k, v in tools.items()))
    top = r.get("top") or []
    if top:
        out.append("  Busiest   " + ", ".join(
            f"{p.get('name')} {p.get('cpu_pct')}%" for p in top[:5]))
    return "\n".join(out)
