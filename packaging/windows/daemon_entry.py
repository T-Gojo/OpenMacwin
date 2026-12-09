#!/usr/bin/env python3
"""Entry point for MacWinShare.exe - the windowless background daemon.

Built with console=False, so it has nowhere to print: anything written to
stdout/stderr in a windowless PyInstaller build goes nowhere, and on some
Windows versions writing to a closed handle raises. The daemon logs to
~/.macwinshare/macwinshare.log instead, which is where `mws log` reads from.

Bare invocation means "start quietly", so the Startup entry and the Start Menu
shortcut can both just run the executable. Any explicit arguments are passed
straight through, which is what lets the installer call
`MacWinShare.exe autostart install`.
"""

import os
import sys

# Frozen builds have no console. Give the standard streams somewhere harmless to
# go before anything can touch them, so a stray print cannot take the daemon
# down. Must happen before macwinshare is imported, since logging grabs stderr.
if sys.stderr is None or sys.stdout is None:
    sink = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = sink
    if sys.stderr is None:
        sys.stderr = sink

from macwinshare.cli import main  # noqa: E402

if __name__ == "__main__":
    argv = sys.argv[1:] or ["start", "--quiet"]
    sys.exit(main(argv))
