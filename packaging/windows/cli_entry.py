#!/usr/bin/env python3
"""Entry point for mws.exe - the console command line.

Same code as the daemon, built with console=True so `mws status`, `mws pair` and
`mws peers` can print. Kept as its own module rather than reusing run.py because
a frozen build has no source tree to add to sys.path.
"""

import sys

from macwinshare.cli import main

if __name__ == "__main__":
    sys.exit(main())
