#!/bin/sh
# MacWinShare Fleet: run once on a Linux machine to connect it to your Mac.
cd "$(dirname "$0")" || exit 1
if [ ! -f ./setup-unix.sh ]; then
  echo "Unzip the whole package first, then run: sh install-linux.sh" >&2
  exit 1
fi
exec sudo sh ./setup-unix.sh "$@"
