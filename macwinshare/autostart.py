"""Run MacWinShare automatically at login, on any of the three platforms.

macOS: a LaunchAgent in ~/Library/LaunchAgents with KeepAlive, pointed at a
generated ~/Applications/MacWinShare.app bundle.

  Why a bundle? macOS attributes background items to an application, and a bare
  interpreter path makes Login Items & Extensions announce "python can run in
  the background". Renaming the interpreter does not help: framework builds of
  Python re-exec themselves into Python.app, so the running image is always
  Python. The fix is to give the agent a real bundle with a CFBundleName and to
  name that bundle in the agent's AssociatedBundleIdentifiers, which is the key
  macOS reads when deciding what to call a background item.

Windows: a hidden-launch .vbs in the per-user Startup folder. It drives the
packaged MacWinShare.exe when one is installed, or pythonw from a source tree;
either way no console window appears. No administrator rights needed.

Linux: a systemd --user unit when systemd is available, otherwise an XDG
autostart .desktop entry. Both carry a proper application name.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .util import current_platform, daemon_argv, home_dir, is_frozen, log_path, resource_dir

BUNDLE_ID = "com.macwinshare.agent"
LAUNCH_AGENT_LABEL = BUNDLE_ID
APP_BUNDLE_NAME = "MacWinShare.app"
WINDOWS_STARTUP_NAME = "MacWinShare.vbs"
LINUX_SERVICE_NAME = "macwinshare.service"
LINUX_DESKTOP_NAME = "macwinshare.desktop"


def project_root() -> Path:
    """Working directory for the daemon.

    From a source tree this is the directory containing the `macwinshare`
    package, which is also where `run.py` lives. A frozen build has neither, so
    it uses the folder the executable was installed into.
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _windowless_python() -> str:
    """pythonw.exe if we can find it, so no terminal appears at login."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate if candidate.exists() else exe)


def _startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is not set; cannot find the Startup folder")
    d = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _launch_agents_dir() -> Path:
    d = Path.home() / "Library" / "LaunchAgents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def app_bundle_path() -> Path:
    """The generated macOS bundle that owns the background item."""
    return Path.home() / "Applications" / APP_BUNDLE_NAME


def _systemd_user_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    d = Path(base) / "systemd" / "user"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _xdg_autostart_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    d = Path(base) / "autostart"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _has_systemd() -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    # "offline"/"failed to connect" means there is no user bus to install into.
    blob = (result.stdout + result.stderr).lower()
    return "failed to connect" not in blob and "offline" not in blob


def autostart_target() -> Path:
    plat = current_platform()
    if plat == "windows":
        return _startup_dir() / WINDOWS_STARTUP_NAME
    if plat == "macos":
        return _launch_agents_dir() / f"{LAUNCH_AGENT_LABEL}.plist"
    if _has_systemd():
        return _systemd_user_dir() / LINUX_SERVICE_NAME
    return _xdg_autostart_dir() / LINUX_DESKTOP_NAME


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------


#: The windowless executable in a packaged install. mws.exe is the console build,
#: so pointing autostart at it would be wrong even though the .vbs hides the
#: window - and "autostart install" is normally run *by* mws.exe (the installer
#: calls it), which is exactly when sys.executable is the wrong answer.
FROZEN_DAEMON_NAME = "MacWinShare.exe"


def _windowless_frozen_daemon() -> Path:
    """The daemon executable beside whichever frozen exe is running."""
    here = Path(sys.executable).resolve()
    sibling = here.with_name(FROZEN_DAEMON_NAME)
    return sibling if sibling.exists() else here


def _windows_launch_command() -> str:
    """The quoted command the startup script runs, source tree or frozen build.

    Inner quotes are doubled, which is how VBS escapes a quote inside a string
    literal; every path is quoted because "Program Files" contains a space.
    """
    if is_frozen():
        # The packaged daemon is already windowless, so it needs no interpreter
        # and no launcher script - just itself.
        parts = [str(_windowless_frozen_daemon()), "start", "--quiet"]
    else:
        root = project_root()
        parts = [_windowless_python(), str(root / "run.py"), "start", "--quiet"]
    # Paths are always quoted, not only when they contain a space: "Program
    # Files" is the default install location and a bare path there would split.
    # Plain flags are left alone so the command stays readable in the .vbs.
    def quote(part: str) -> str:
        plain = part.replace("-", "").replace("_", "").replace(".", "")
        return part if plain.isalnum() else f'""{part}""'

    return " ".join(quote(p) for p in parts)


def _install_windows() -> Path:
    target = autostart_target()
    root = project_root()

    # VBS rather than a .cmd so no console window flashes at login, even when
    # the target is the console build.
    lines = [
        "' MacWinShare - starts the clipboard bridge at login.",
        "' Created by \"macwinshare autostart install\"; delete this file to disable.",
        'Set shell = CreateObject("WScript.Shell")',
        f'shell.CurrentDirectory = "{root}"',
        f'shell.Run "{_windows_launch_command()}", 0, False',
        "",
    ]
    target.write_text("\r\n".join(lines), encoding="utf-8")
    return target


def _uninstall_windows() -> bool:
    target = autostart_target()
    if target.exists():
        target.unlink()
        return True
    return False


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------

_INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>MacWin Share</string>
  <key>CFBundleDisplayName</key>
  <string>MacWin Share</string>
  <key>CFBundleIdentifier</key>
  <string>{bundle_id}</string>
  <key>CFBundleExecutable</key>
  <string>MacWinShare</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>{version}</string>
  <key>CFBundleVersion</key>
  <string>{version}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleIconFile</key>
  <string>MacWinShare</string>
  <!-- Background agent: no Dock icon, no menu bar. LSBackgroundOnly is
       deliberately absent - it stops macOS showing the Accessibility prompt,
       and being able to ask for that is the whole point of this bundle. -->
  <key>LSUIElement</key>
  <true/>
  <key>NSHumanReadableCopyright</key>
  <string>MacWinShare - clipboard and input sharing</string>
</dict>
</plist>
"""


def _icon_source() -> Path | None:
    icon = resource_dir() / "assets" / "MacWinShare.icns"
    return icon if icon.exists() else None


def _framework_python() -> Path | None:
    """The real interpreter binary, when one can stand in as a bundle executable.

    macOS decides who owns a permission like Accessibility from the *executable*
    a process was launched from. A bundle whose executable is a shell script is
    no use for that: the script is not something TCC will attribute a grant to,
    and `exec` replaces it with Python anyway, so the grant would follow Python
    rather than us.

    Framework builds of Python ship the actual Mach-O interpreter inside
    `Resources/Python.app`, and it can be copied out and used directly as our
    own bundle's executable. It finds its standard library and site-packages
    through the `pyvenv.cfg` written next to it, so the copy behaves exactly
    like the virtualenv it came from - and the process keeps our bundle's
    identity instead of re-execing into Python.app.

    Returns None when that is not possible, in which case we fall back to a
    script launcher: the clipboard works fine, only input sharing needs this.
    """
    if sys.prefix == sys.base_prefix:
        return None  # not a virtualenv, so there is no pyvenv.cfg to lean on
    stub = (
        Path(sys.base_prefix) / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    )
    return stub if stub.exists() else None


def _build_app_bundle(python: str, root: Path) -> tuple[Path, list[str]]:
    """Create ~/Applications/MacWinShare.app wrapping the daemon.

    Returns the launcher path and the full argument list launchd should run.

    The bundle gives macOS a real application - a name, an icon, an identifier -
    to hang both the login item and the Accessibility grant on.
    """
    bundle = app_bundle_path()
    contents = bundle / "Contents"
    macos_dir = contents / "MacOS"
    resources = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)

    (contents / "Info.plist").write_text(
        _INFO_PLIST.format(bundle_id=BUNDLE_ID, version=__version__), encoding="utf-8"
    )

    icon = _icon_source()
    if icon is not None:
        shutil.copyfile(icon, resources / "MacWinShare.icns")

    launcher = macos_dir / "MacWinShare"
    if launcher.exists() or launcher.is_symlink():
        launcher.unlink()

    stub = _framework_python()
    if stub is not None:
        # Real interpreter as our executable, so the bundle owns its permissions.
        shutil.copyfile(stub, launcher)
        launcher.chmod(0o755)

        (contents / "pyvenv.cfg").write_text(
            f"home = {Path(sys.base_prefix) / 'bin'}\n"
            "include-system-site-packages = false\n"
            f"version = {sys.version.split()[0]}\n",
            encoding="utf-8",
        )
        # Contents becomes sys.prefix, so its lib/ must hold site-packages.
        lib_link = contents / "lib"
        if lib_link.is_symlink() or lib_link.exists():
            if lib_link.is_symlink():
                lib_link.unlink()
            elif lib_link.is_dir():
                shutil.rmtree(lib_link, ignore_errors=True)
        lib_link.symlink_to(Path(sys.prefix) / "lib")

        args = [str(launcher), str(root / "run.py"), "start", "--quiet"]
    else:
        # No framework interpreter to borrow: a script launcher still runs the
        # daemon and names the login item, it just cannot hold an Accessibility
        # grant, so input sharing will not work from the login item.
        launcher.write_text(
            "#!/bin/sh\n"
            "# MacWinShare background agent. Generated by 'macwinshare autostart\n"
            "# install' - edit the project, not this file.\n"
            f'cd "{root}" || exit 1\n'
            f'exec "{python}" "{root / "run.py"}" start --quiet\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        args = [str(launcher)]

    # An unsigned bundle that changed on disk keeps its old identity in the
    # launch services database; nudge it so the new name and icon are picked up.
    if shutil.which("touch"):
        subprocess.run(["touch", str(bundle)], check=False)
    return bundle, args


def _plist(program_args: list[str], root: Path) -> str:
    out_log = home_dir() / "launchd.out.log"
    err_log = home_dir() / "launchd.err.log"
    args_xml = "\n".join(f"    <string>{a}</string>" for a in program_args)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LAUNCH_AGENT_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args_xml}
  </array>
  <!-- Tells macOS which application this background item belongs to, so Login
       Items & Extensions shows "MacWinShare" rather than "python". -->
  <key>AssociatedBundleIdentifiers</key>
  <array>
    <string>{BUNDLE_ID}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>{root}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key>
    <string>{root}</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>StandardOutPath</key>
  <string>{out_log}</string>
  <key>StandardErrorPath</key>
  <string>{err_log}</string>
</dict>
</plist>
"""


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["launchctl", *args], capture_output=True, text=True, check=False
    )


def _agent_registered(uid: int) -> bool:
    return _launchctl("print", f"gui/{uid}/{LAUNCH_AGENT_LABEL}").returncode == 0


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def _install_macos() -> Path:
    root = project_root()
    _bundle, program_args = _build_app_bundle(sys.executable, root)

    target = autostart_target()
    target.write_text(_plist(program_args, root), encoding="utf-8")

    uid = os.getuid()
    # bootout first so a reinstall picks up the new plist. It is asynchronous:
    # bootstrapping while the previous job is still going away fails, and
    # launchctl has a habit of reporting that failure as success. Wait for the
    # old job to actually disappear before loading the new one.
    _launchctl("bootout", f"gui/{uid}/{LAUNCH_AGENT_LABEL}")
    _wait_for(lambda: not _agent_registered(uid))

    result = _launchctl("bootstrap", f"gui/{uid}", str(target))
    if result.returncode != 0:
        # Older macOS releases only understand load.
        result = _launchctl("load", "-w", str(target))

    # Do not trust the exit status - confirm the job is really registered, so we
    # never tell the user autostart is installed when nothing was loaded.
    if not _wait_for(lambda: _agent_registered(uid)):
        detail = (result.stderr or result.stdout or "").strip() or "no output"
        raise RuntimeError(f"launchctl did not register the agent: {detail}")
    return target


def _uninstall_macos() -> bool:
    target = autostart_target()
    uid = os.getuid()
    _launchctl("bootout", f"gui/{uid}/{LAUNCH_AGENT_LABEL}")
    _launchctl("unload", str(target))

    removed = False
    if target.exists():
        target.unlink()
        removed = True
    bundle = app_bundle_path()
    if bundle.exists():
        shutil.rmtree(bundle, ignore_errors=True)
        removed = True
    return removed


# ---------------------------------------------------------------------------
# Linux
# ---------------------------------------------------------------------------


def _systemd_unit(command: str, root: Path) -> str:
    return f"""[Unit]
Description=MacWinShare clipboard bridge
Documentation=https://github.com/macwinshare
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory={root}
ExecStart={command}
Environment=PYTHONPATH={root}
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
"""


def _desktop_entry(command: str, root: Path) -> str:
    return f"""[Desktop Entry]
Type=Application
Name=MacWinShare
GenericName=Clipboard bridge
Comment=Share clipboard text, images and files with other machines
Exec={command}
Path={root}
Terminal=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
"""


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["systemctl", "--user", *args], capture_output=True, text=True, check=False
    )


def _install_linux() -> Path:
    root = project_root()
    command = shlex.join(daemon_argv("start", "--quiet"))

    if _has_systemd():
        target = _systemd_user_dir() / LINUX_SERVICE_NAME
        target.write_text(_systemd_unit(command, root), encoding="utf-8")
        # A user unit starts with a bare environment, but the clipboard helpers
        # need to reach the display server. Without these the daemon runs and
        # syncs nothing, which is the most confusing failure mode there is.
        _systemctl(
            "import-environment",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "XAUTHORITY",
            "XDG_RUNTIME_DIR",
            "XDG_SESSION_TYPE",
            "XDG_CURRENT_DESKTOP",
        )
        _systemctl("daemon-reload")
        result = _systemctl("enable", "--now", LINUX_SERVICE_NAME)
        if result.returncode != 0:
            raise RuntimeError(
                f"systemctl could not enable the unit: {result.stderr.strip()}"
            )
        return target

    target = _xdg_autostart_dir() / LINUX_DESKTOP_NAME
    target.write_text(_desktop_entry(command, root), encoding="utf-8")
    target.chmod(0o755)
    return target


def _uninstall_linux() -> bool:
    removed = False
    unit = _systemd_user_dir() / LINUX_SERVICE_NAME
    if unit.exists():
        _systemctl("disable", "--now", LINUX_SERVICE_NAME)
        unit.unlink()
        _systemctl("daemon-reload")
        removed = True
    desktop = _xdg_autostart_dir() / LINUX_DESKTOP_NAME
    if desktop.exists():
        desktop.unlink()
        removed = True
    return removed


# ---------------------------------------------------------------------------
# public
# ---------------------------------------------------------------------------


def install() -> Path:
    plat = current_platform()
    if plat == "windows":
        return _install_windows()
    if plat == "macos":
        return _install_macos()
    if plat == "linux":
        return _install_linux()
    raise RuntimeError(f"autostart is not implemented for {plat}")


def uninstall() -> bool:
    plat = current_platform()
    if plat == "windows":
        return _uninstall_windows()
    if plat == "macos":
        return _uninstall_macos()
    if plat == "linux":
        return _uninstall_linux()
    raise RuntimeError(f"autostart is not implemented for {plat}")


def is_installed() -> bool:
    return autostart_target().exists()


def describe() -> str:
    target = autostart_target()
    state = "installed" if target.exists() else "not installed"
    lines = [f"autostart: {state} ({target})"]
    if current_platform() == "macos":
        bundle = app_bundle_path()
        lines.append(
            f"app bundle: {'present' if bundle.exists() else 'missing'} ({bundle})"
        )
    lines.append(f"log: {log_path()}")
    return "\n".join(lines)
