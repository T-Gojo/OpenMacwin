# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Windows build.

Produces one folder holding two executables that share a single copy of the
interpreter and the dependencies:

    MacWinShare.exe   windowless background daemon (what autostart runs)
    mws.exe           console command line (pair, status, peers, send, doctor)

Build it with:

    pyinstaller --noconfirm packaging\\windows\\MacWinShare.spec

onedir rather than onefile, deliberately:
  * onefile unpacks the whole bundle to %TEMP% on every launch, which is slow
    for something that starts at login and is a common false positive for
    antivirus heuristics;
  * the daemon and the CLI can share one dependency set instead of shipping
    cryptography and Pillow twice;
  * an installer is copying a folder either way.

This spec must run on Windows. PyInstaller freezes the interpreter it is running
under and cannot cross-compile, so a Windows build has to happen on Windows -
see build.ps1 for local builds and .github/workflows/windows-installer.yml for
CI ones.
"""

import sys
from pathlib import Path

# SPECPATH is injected by PyInstaller and points at this file's directory.
HERE = Path(SPECPATH).resolve()  # noqa: F821
ROOT = HERE.parent.parent

if sys.platform != "win32":
    raise SystemExit(
        "This spec builds the Windows executables and must run on Windows.\n"
        "PyInstaller cannot cross-compile. Use CI (windows-installer.yml) or a "
        "Windows machine."
    )

ICON = str(HERE / "MacWinShare.ico")

# Bundled read-only assets, reachable at runtime through util.resource_dir().
DATAS = [
    (str(ROOT / "assets" / "MacWinShare.icns"), "assets"),
    (str(HERE / "MacWinShare.ico"), "assets"),
]

# The platform backends are imported inside functions, on the branch that
# matches the running OS. PyInstaller's static analysis normally follows those,
# but naming them makes the bundle independent of that - a missed backend is a
# daemon that runs and syncs nothing, which is the worst failure to debug.
HIDDEN = [
    "macwinshare.clipboard.win32",
    "macwinshare.inputshare.injector",
    "macwinshare.inputshare.keymap",
    "macwinshare.inputshare.shortcuts",
]

# macOS- and Linux-only backends would drag in PyObjC and fail to resolve here.
EXCLUDES = [
    "macwinshare.clipboard.macos",
    "macwinshare.clipboard.linux",
    "macwinshare.inputshare.controller",
    "AppKit",
    "Foundation",
    "Quartz",
    "objc",
    "tkinter",
]


def analyse(script):
    return Analysis(  # noqa: F821
        [str(HERE / script)],
        pathex=[str(ROOT)],
        binaries=[],
        datas=DATAS,
        hiddenimports=HIDDEN,
        hookspath=[],
        runtime_hooks=[],
        excludes=EXCLUDES,
        noarchive=False,
    )


daemon_a = analyse("daemon_entry.py")
cli_a = analyse("cli_entry.py")

daemon_pyz = PYZ(daemon_a.pure)  # noqa: F821
cli_pyz = PYZ(cli_a.pure)  # noqa: F821

daemon_exe = EXE(  # noqa: F821
    daemon_pyz,
    daemon_a.scripts,
    [],
    exclude_binaries=True,
    name="MacWinShare",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # No console: this one starts at login and must not flash a window.
    console=False,
    disable_windowed_traceback=False,
    icon=ICON,
    version=str(HERE / "version_info.txt"),
)

cli_exe = EXE(  # noqa: F821
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="mws",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=ICON,
    version=str(HERE / "version_info.txt"),
)

# Both Analysis objects import the same module graph (macwinshare.cli), so their
# binaries and datas are identical and COLLECT deduplicates them by destination.
# Both are passed anyway: if the graphs ever diverge, the CLI keeps whatever it
# needs rather than failing at runtime on a missing module.
COLLECT(  # noqa: F821
    daemon_exe,
    daemon_a.binaries,
    daemon_a.datas,
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MacWinShare",
)
