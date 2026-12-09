#!/usr/bin/env python3
"""Launcher that works from any working directory.

Autostart entries point at this file so `macwinshare` is importable without the
package being pip-installed or the CWD being right.
"""

import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from macwinshare.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
