#!/bin/sh
# MacWinShare Fleet: double-click on another Mac to connect it to your main Mac.
cd "$(dirname "$0")" || exit 1
if [ ! -f ./setup-unix.sh ]; then
  echo "Unzip the whole package first, then double-click Install-Mac.command."
  read -r _
  exit 1
fi
sudo sh ./setup-unix.sh
echo ""
printf "Press Enter to close..."
read -r _
