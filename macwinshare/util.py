"""Paths, logging and small helpers shared across the app."""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import socket
import sys
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "MacWinShare"


def home_dir() -> Path:
    """Config/state directory. Created on demand."""
    override = os.environ.get("MACWINSHARE_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".macwinshare"
    base.mkdir(parents=True, exist_ok=True)
    return base


def is_frozen() -> bool:
    """True when running from a PyInstaller build rather than a source tree.

    Frozen builds have no interpreter to invoke and no `run.py` beside them, so
    anything that reconstructs a command line - autostart entries, re-launching
    ourselves - has to branch on this.
    """
    return getattr(sys, "frozen", False)


def resource_dir() -> Path:
    """Directory holding bundled read-only assets (icons and the like).

    PyInstaller unpacks data files to `sys._MEIPASS`; from a source tree they sit
    beside the package.
    """
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        return Path(bundled)
    return Path(__file__).resolve().parent.parent


def daemon_argv(*extra: str) -> list[str]:
    """The argv that starts this program again, whether frozen or not.

    Frozen: the executable itself takes the subcommand. Source: the interpreter
    runs `run.py`, which is what puts the package on `sys.path`.
    """
    if is_frozen():
        return [sys.executable, *extra]
    launcher = Path(__file__).resolve().parent.parent / "run.py"
    return [sys.executable, str(launcher), *extra]


def received_dir() -> Path:
    """Where inbound files are written. Shown to the user, so keep it friendly."""
    d = Path.home() / APP_NAME / "Received"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path() -> Path:
    return home_dir() / "macwinshare.log"


def pid_path() -> Path:
    return home_dir() / "macwinshare.pid"


_log_ready = False


def setup_logging(verbose: bool = False, to_stderr: bool = True) -> logging.Logger:
    global _log_ready
    log = logging.getLogger("macwinshare")
    if _log_ready:
        return log
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")

    fh = RotatingFileHandler(log_path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)

    if to_stderr:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)

    _log_ready = True
    return log


def logger() -> logging.Logger:
    return logging.getLogger("macwinshare")


def current_platform() -> str:
    s = sys.platform
    if s == "darwin":
        return "macos"
    if s.startswith("win"):
        return "windows"
    return "linux"


def default_device_name() -> str:
    try:
        host = socket.gethostname().split(".")[0]
    except Exception:
        host = "device"
    return f"{host} ({platform.system()})"


def new_device_id() -> str:
    return uuid.uuid4().hex[:16]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def human_bytes(n: int) -> str:
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < step or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= step
    return f"{n:.1f} GB"


def safe_filename(name: str) -> str:
    """Strip anything that could escape the download directory."""
    name = os.path.basename(name.replace("\\", "/").rstrip("/"))
    bad = '<>:"|?*\0'
    name = "".join("_" if c in bad or ord(c) < 32 else c for c in name)
    name = name.strip(" .")
    return name or "unnamed"


def process_alive(pid: int) -> bool:
    """Is this PID running?

    Note: os.kill(pid, 0) is not usable on Windows - CPython routes any signal
    other than CTRL_C/CTRL_BREAK to TerminateProcess, so the "check" would kill
    the process. Hence the ctypes path.
    """
    if pid <= 0:
        return False
    if current_platform() == "windows":
        import ctypes

        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    return True


def terminate_process(pid: int) -> bool:
    if not process_alive(pid):
        return False
    if current_platform() == "windows":
        import ctypes

        PROCESS_TERMINATE = 0x0001
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 0))
        finally:
            kernel32.CloseHandle(handle)
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def read_pid() -> int | None:
    try:
        pid = int(pid_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if process_alive(pid) else None


def write_pid() -> None:
    pid_path().write_text(str(os.getpid()), encoding="utf-8")


def clear_pid() -> None:
    try:
        pid_path().unlink()
    except OSError:
        pass


def unique_path(directory: Path, name: str) -> Path:
    """Return a path in `directory` for `name`, adding ` (2)` etc. if taken."""
    p = directory / name
    if not p.exists():
        return p
    stem, suffix = p.stem, p.suffix
    for i in range(2, 10000):
        cand = directory / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
    raise OSError("could not find a free filename")
