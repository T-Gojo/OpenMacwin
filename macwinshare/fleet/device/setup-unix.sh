#!/bin/sh
# MacWinShare Fleet: one-time setup for a Linux machine or another Mac.
#
# Run once with sudo:   sudo sh setup-unix.sh      (from the unzipped package)
# or paste the one-line command printed by `mws fleet enroll`.
# Afterwards the Mac reaches this machine over SSH with its own key, with no
# password, and (if the package allows full admin) runs sudo without prompting:
#
#   * OpenSSH server installed, enabled, started (Remote Login on a Mac)
#   * the Mac's key in ~/.ssh/authorized_keys of the account that ran sudo
#   * /etc/sudoers.d/mws-fleet (NOPASSWD) when the package grants full admin
#   * port 22 allowed in ufw / firewalld when they are active
#   * optional bidirectional key + `mac` command if bidirectional mode is chosen
#   * /etc/mws-fleet/device.json, this machine's fleet identity
#
# The enrollment arrives as MWSF_* variables (served one-liner) or enroll.env
# next to this script. Keep this file ASCII: the one-liner checks its hash.
set -eu

say() { printf '==> %s\n' "$*"; }
ok() { printf '    %s\n' "$*"; }
warn() { printf '    ! %s\n' "$*" >&2; }
die() { printf 'Setup failed: %s\n' "$*" >&2; exit 1; }

clean_name() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^[-.]+//; s/[-.]+$//' | cut -c1-40
}

sha256_hex() {
  if command -v sha256sum >/dev/null 2>&1; then
    printf '%s' "$1" | sha256sum | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    printf '%s' "$1" | shasum -a 256 | awk '{print $1}'
  elif command -v openssl >/dev/null 2>&1; then
    printf '%s' "$1" | openssl dgst -sha256 | awk '{print $NF}'
  else
    printf ''
  fi
}

json_field() {
  # Extract simple string value from single-line JSON: json_field key file
  [ -f "$2" ] || return 0
  sed -n "s/.*\"$1\":\"\\([^\"]*\\)\".*/\\1/p" "$2" | head -n1
}

ARG_MODE=""
ARG_NAME=""
ONECLICK=${MWSF_ONECLICK:-0}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --mode) ARG_MODE=$2; shift 2 ;;
    --name) ARG_NAME=$2; shift 2 ;;
    --oneclick) ONECLICK=1; shift ;;
    *) shift ;;
  esac
done

if [ -z "${MWSF_TOKEN:-}" ]; then
  here=$(cd "$(dirname "$0")" && pwd)
  [ -f "$here/enroll.env" ] || die "enroll.env not found next to this script; run it from the unzipped package"
  # shellcheck disable=SC1091
  . "$here/enroll.env"
fi

[ -n "$ARG_MODE" ] && MWSF_MODE=$ARG_MODE
[ -n "$ARG_NAME" ] && MWSF_NAME=$ARG_NAME
OS=$(uname -s)

# ---- one-click native GUI dialog before sudo (if mode is 'ask') -----------------
if [ "$(id -u)" -ne 0 ] && [ "$ONECLICK" = 1 ] && [ "${MWSF_QUIET:-0}" != 1 ] && [ "${MWSF_MODE:-ask}" = ask ]; then
  if [ "$OS" = Darwin ] && command -v osascript >/dev/null 2>&1; then
    btn=$(osascript - "$MWSF_MAC_NAME" <<'APPLESCRIPT' 2>/dev/null || echo "Cancel"
on run argv
  set macName to item 1 of argv
  return button returned of (display dialog "Connect this Mac to " & macName & ".\n\nChoose control direction:" buttons {"Cancel", "Bidirectional", "One-Way"} default button "One-Way" with title "MacWinShare Fleet - One-Click Setup")
end run
APPLESCRIPT
)
    case "$btn" in
      Bidirectional) MWSF_MODE=bidirectional ;;
      One-Way) MWSF_MODE=one-way ;;
      *) echo "Cancelled."; exit 0 ;;
    esac
  elif [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    if zenity --question --title="MacWinShare Fleet - One-Click Setup" \
      --text="Connect this machine to $MWSF_MAC_NAME.\n\nChoose control mode:" \
      --ok-label="One-Way (Mac controls this machine)" \
      --cancel-label="Bidirectional (Both ways)" 2>/dev/null; then
      MWSF_MODE=one-way
    else
      rc=$?
      [ "$rc" = 1 ] && MWSF_MODE=bidirectional || exit 0
    fi
  fi
fi

if [ "$(id -u)" -ne 0 ]; then
  if [ -f "$0" ] && command -v sudo >/dev/null 2>&1; then
    echo "Asking for administrator rights (one-time setup)..."
    set --
    [ "$ONECLICK" = 1 ] && set -- "$@" --oneclick
    [ -n "${MWSF_MODE:-}" ] && set -- "$@" --mode "$MWSF_MODE"
    [ -n "${MWSF_NAME:-}" ] && set -- "$@" --name "$MWSF_NAME"
    exec sudo sh "$0" "$@"
  fi
  die "run this with sudo"
fi
USER_NAME=${MWSF_USER:-${SUDO_USER:-}}
[ -n "$USER_NAME" ] || die "run this with sudo from your own account (not as root directly)"
id "$USER_NAME" >/dev/null 2>&1 || die "no such user: $USER_NAME"
if [ "$OS" = Darwin ]; then
  HOME_DIR=$(dscl . -read "/Users/$USER_NAME" NFSHomeDirectory 2>/dev/null | awk '{print $2}')
else
  HOME_DIR=$(getent passwd "$USER_NAME" 2>/dev/null | cut -d: -f6)
fi
[ -n "$HOME_DIR" ] || HOME_DIR=$(eval echo "~$USER_NAME")
GROUP_NAME=$(id -gn "$USER_NAME")
HOSTNAME_SHORT=$(hostname 2>/dev/null | cut -d. -f1)

INTERACTIVE=0
if [ "${MWSF_QUIET:-0}" != 1 ] && [ -t 1 ] && [ -r /dev/tty ]; then
  INTERACTIVE=1
fi

EXISTING_FILE=/etc/mws-fleet/device.json
EXISTING_ID=$(json_field id "$EXISTING_FILE")
EXISTING_NAME=$(json_field name "$EXISTING_FILE")
EXISTING_MODE=$(json_field mode "$EXISTING_FILE")

# ---- device id, name & control direction -----------------------------------------
DEVICE_ID=${MWSF_ID:-auto}
if [ -z "$DEVICE_ID" ] || [ "$DEVICE_ID" = auto ]; then
  if [ -n "$EXISTING_ID" ]; then
    DEVICE_ID=$EXISTING_ID
  else
    DEVICE_ID=$(od -An -tx1 -N6 /dev/urandom 2>/dev/null | tr -d ' \n')
    [ -n "$DEVICE_ID" ] || DEVICE_ID="dev$(date +%s)"
  fi
fi

PRESET_NAME=${MWSF_NAME:-auto}
if [ -n "$PRESET_NAME" ] && [ "$PRESET_NAME" != auto ]; then
  DEFAULT_NAME=$(clean_name "$PRESET_NAME")
elif [ -n "$EXISTING_NAME" ]; then
  DEFAULT_NAME=$(clean_name "$EXISTING_NAME")
else
  DEFAULT_NAME=$(clean_name "$HOSTNAME_SHORT")
fi
[ -n "$DEFAULT_NAME" ] || DEFAULT_NAME="unix-node"

echo
echo "MacWinShare Fleet - One-Time Device Setup (connecting to $MWSF_MAC_NAME)"
echo "------------------------------------------------------------------------"

DEVICE_NAME=$DEFAULT_NAME
if [ "$INTERACTIVE" = 1 ] && [ "$ONECLICK" != 1 ] && { [ -z "$PRESET_NAME" ] || [ "$PRESET_NAME" = auto ]; }; then
  printf 'Device name on your Mac [%s]: ' "$DEFAULT_NAME"
  IFS= read -r ans < /dev/tty || ans=""
  if [ -n "$ans" ]; then
    cleaned=$(clean_name "$ans")
    [ -n "$cleaned" ] && DEVICE_NAME=$cleaned
  fi
fi

CFG_MODE=${MWSF_MODE:-ask}
DEFAULT_MODE=${MWSF_DEFAULT_MODE:-one-way}
if [ "$EXISTING_MODE" = "one-way" ] || [ "$EXISTING_MODE" = "bidirectional" ]; then
  DEFAULT_MODE=$EXISTING_MODE
fi

if [ "$CFG_MODE" = "one-way" ] || [ "$CFG_MODE" = "bidirectional" ]; then
  CHOSEN_MODE=$CFG_MODE
else
  CHOSEN_MODE=$DEFAULT_MODE
fi

if [ "$CFG_MODE" = ask ] && [ "$INTERACTIVE" = 1 ] && [ "$ONECLICK" != 1 ]; then
  def_num=1
  [ "$DEFAULT_MODE" = bidirectional ] && def_num=2
  echo
  echo "Choose control mode with $MWSF_MAC_NAME:"
  echo "  [1] One-way       - Only your Mac controls this machine (cannot SSH back into Mac)"
  echo "  [2] Bidirectional - Both ways: Mac controls this machine AND this machine can run \`mac\` / \`ssh mac\`"
  printf 'Select 1 or 2 [%s]: ' "$def_num"
  IFS= read -r choice < /dev/tty || choice=""
  case "$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')" in
    2|bidirectional|bi) CHOSEN_MODE=bidirectional ;;
    1|one-way|oneway) CHOSEN_MODE=one-way ;;
  esac
fi

echo
echo "Device : $DEVICE_NAME ($HOSTNAME_SHORT)"
echo "Control: $CHOSEN_MODE"
echo
say "Remote sign-in account: $USER_NAME"

port_open() {
  if command -v nc >/dev/null 2>&1; then nc -z -w 2 127.0.0.1 22 >/dev/null 2>&1; return $?; fi
  (exec 3<>/dev/tcp/127.0.0.1/22) >/dev/null 2>&1
}

# ---- SSH server ----------------------------------------------------------------
say "SSH server"
if [ "$OS" = Darwin ]; then
  if ! port_open; then
    systemsetup -setremotelogin on >/dev/null 2>&1 || true
    if ! port_open; then
      launchctl enable system/com.openssh.sshd >/dev/null 2>&1 || true
      launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist >/dev/null 2>&1 || true
    fi
  fi
  if dscl . -read /Groups/com.apple.access_ssh >/dev/null 2>&1; then
    dseditgroup -o edit -a "$USER_NAME" -t user com.apple.access_ssh >/dev/null 2>&1 || true
  fi
  if port_open; then ok "Remote Login is on."
  else warn "Turn on System Settings > General > Sharing > Remote Login, then run this again."; exit 1; fi
else
  if ! command -v sshd >/dev/null 2>&1 && [ ! -x /usr/sbin/sshd ]; then
    ok "Installing openssh-server..."
    if command -v apt-get >/dev/null 2>&1; then
      DEBIAN_FRONTEND=noninteractive apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq openssh-server
    elif command -v dnf >/dev/null 2>&1; then dnf install -y -q openssh-server
    elif command -v yum >/dev/null 2>&1; then yum install -y -q openssh-server
    elif command -v pacman >/dev/null 2>&1; then pacman -Sy --noconfirm --needed openssh
    elif command -v zypper >/dev/null 2>&1; then zypper -n -q install openssh-server
    elif command -v apk >/dev/null 2>&1; then apk add -q openssh-server
    else die "no known package manager; install an SSH server and run this again"; fi
  fi
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl enable --now ssh >/dev/null 2>&1 || systemctl enable --now sshd >/dev/null 2>&1 || true
  elif command -v rc-update >/dev/null 2>&1; then
    rc-update add sshd default >/dev/null 2>&1 || true; rc-service sshd start >/dev/null 2>&1 || true
  else
    service ssh start >/dev/null 2>&1 || service sshd start >/dev/null 2>&1 || true
  fi
  [ -f /etc/ssh/ssh_host_ed25519_key ] || ssh-keygen -A >/dev/null 2>&1 || true
  if port_open; then ok "Running, starts at boot."; else warn "sshd is installed but not answering on port 22 yet."; fi

  say "Firewall"
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow 22/tcp >/dev/null && ok "ufw: port 22 allowed."
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd --permanent --add-service=ssh >/dev/null && firewall-cmd --reload >/dev/null && ok "firewalld: ssh allowed."
  else ok "No active firewall to change."; fi
fi
HOST_KEY=$(awk '{print $1" "$2}' /etc/ssh/ssh_host_ed25519_key.pub 2>/dev/null || true)

# ---- the Mac's key ---------------------------------------------------------------
say "Authorising $MWSF_MAC_NAME's key"
mkdir -p "$HOME_DIR/.ssh"
touch "$HOME_DIR/.ssh/authorized_keys"
KEY_BODY=$(printf '%s' "$MWSF_PUBKEY" | awk '{print $2}')
if grep -qF "$KEY_BODY" "$HOME_DIR/.ssh/authorized_keys"; then
  ok "Already in $HOME_DIR/.ssh/authorized_keys"
else
  if [ -s "$HOME_DIR/.ssh/authorized_keys" ] && [ "$(tail -c1 "$HOME_DIR/.ssh/authorized_keys" | od -An -c | tr -d ' ')" != '\n' ]; then
    printf '\n' >> "$HOME_DIR/.ssh/authorized_keys"
  fi
  printf '%s\n' "$MWSF_PUBKEY" >> "$HOME_DIR/.ssh/authorized_keys"
  ok "Added to $HOME_DIR/.ssh/authorized_keys"
fi
chown "$USER_NAME:$GROUP_NAME" "$HOME_DIR/.ssh" "$HOME_DIR/.ssh/authorized_keys"
chmod 700 "$HOME_DIR/.ssh"
chmod 600 "$HOME_DIR/.ssh/authorized_keys"
command -v restorecon >/dev/null 2>&1 && restorecon -R "$HOME_DIR/.ssh" >/dev/null 2>&1 || true

# ---- admin without prompts -------------------------------------------------------
ADMIN=0
if [ "${MWSF_ADMIN:-0}" = 1 ]; then
  say "Admin rights without password prompts"
  mkdir -p /etc/sudoers.d
  tmp=$(mktemp)
  printf '# MacWinShare Fleet: lets the Mac run sudo here without a password prompt.\n%s ALL=(ALL) NOPASSWD: ALL\n' "$USER_NAME" > "$tmp"
  if visudo -cf "$tmp" >/dev/null 2>&1; then
    install -m 0440 -o root "$tmp" /etc/sudoers.d/mws-fleet
    if [ "$OS" = Darwin ]; then chgrp wheel /etc/sudoers.d/mws-fleet; fi
    ADMIN=1
    ok "$USER_NAME can sudo without a password (/etc/sudoers.d/mws-fleet)."
  else
    warn "visudo rejected the rule; leaving sudo as it is."
  fi
  rm -f "$tmp"
fi

# ---- control direction (reverse SSH client if bidirectional) ---------------------
DEVICE_PUBKEY=""
REV_KEY="$HOME_DIR/.ssh/mws_fleet_ed25519"
REV_KH="$HOME_DIR/.ssh/mws_fleet_known_hosts"
SSH_CFG="$HOME_DIR/.ssh/config"
BIN_DIR="$HOME_DIR/.local/bin"
MAC_BIN="$BIN_DIR/mac"
if [ "$CHOSEN_MODE" = bidirectional ]; then
  say "Bidirectional access (this machine -> $MWSF_MAC_NAME)"
  if [ ! -f "$REV_KEY" ]; then
    ssh-keygen -q -t ed25519 -N '' -C "mws-fleet-device:$DEVICE_ID" -f "$REV_KEY"
  fi
  DEVICE_PUBKEY=$(cat "$REV_KEY.pub" | tr -d '\r\n')
  MAC_HOST=$(printf '%s' "${MWSF_MAC_IPS:-}" | awk '{print $1}')
  [ -n "$MAC_HOST" ] || MAC_HOST=${MWSF_MAC_MDNS:-mac.local}
  MAC_USER=${MWSF_MAC_USER:-mac}
  if [ -n "${MWSF_MAC_HOST_KEY:-}" ]; then
    printf 'mwsfleet-mac %s\n' "$MWSF_MAC_HOST_KEY" > "$REV_KH"
    chmod 600 "$REV_KH"
    chown "$USER_NAME:$GROUP_NAME" "$REV_KH"
    STRICT_LINES=$(printf '  HostKeyAlias mwsfleet-mac\n  UserKnownHostsFile ~/.ssh/mws_fleet_known_hosts\n  StrictHostKeyChecking yes')
  else
    STRICT_LINES="  StrictHostKeyChecking accept-new"
  fi
  touch "$SSH_CFG"
  awk '/^# >>> mws-fleet/{skip=1} !skip{print} /^# <<< mws-fleet <<</{skip=0}' "$SSH_CFG" > "$SSH_CFG.mwsf"
  {
    echo "# >>> mws-fleet (managed by the Mac; do not edit) >>>"
    echo "Host mac"
    echo "  HostName $MAC_HOST"
    echo "  User $MAC_USER"
    echo "  IdentityFile ~/.ssh/mws_fleet_ed25519"
    echo "  IdentitiesOnly yes"
    printf '%s\n' "$STRICT_LINES"
    echo "  ServerAliveInterval 15"
    echo "# <<< mws-fleet <<<"
    echo ""
    cat "$SSH_CFG.mwsf"
  } > "$SSH_CFG"
  rm -f "$SSH_CFG.mwsf"
  mkdir -p "$BIN_DIR"
  cat > "$MAC_BIN" <<'EOF'
#!/bin/sh
# MacWinShare Fleet: reach your Mac.
if [ "$#" -eq 0 ]; then exec ssh mac; else exec ssh mac "$@"; fi
EOF
  chmod 755 "$MAC_BIN"
  chmod 600 "$REV_KEY" "$SSH_CFG"
  chmod 644 "$REV_KEY.pub"
  chown "$USER_NAME:$GROUP_NAME" "$REV_KEY" "$REV_KEY.pub" "$SSH_CFG" "$BIN_DIR" "$MAC_BIN"
  ok "Prepared \`mac\` (\`ssh mac\`) key; your Mac will authorise it on connect."
else
  if [ -f "$SSH_CFG" ]; then
    awk '/^# >>> mws-fleet/{skip=1} !skip{print} /^# <<< mws-fleet <<</{skip=0}' "$SSH_CFG" > "$SSH_CFG.mwsf" && cat "$SSH_CFG.mwsf" > "$SSH_CFG"
    rm -f "$SSH_CFG.mwsf"
    chown "$USER_NAME:$GROUP_NAME" "$SSH_CFG"
  fi
  rm -f "$REV_KEY" "$REV_KEY.pub" "$REV_KH" "$MAC_BIN"
fi

# ---- power -----------------------------------------------------------------------
if [ "${MWSF_KEEP_AWAKE:-0}" = 1 ]; then
  say "Power"
  if [ "$OS" = Darwin ]; then
    pmset -c sleep 0 >/dev/null 2>&1 && ok "Never sleeps while plugged in."
  elif command -v systemctl >/dev/null 2>&1; then
    systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1 && ok "Sleep disabled."
  fi
fi

# ---- hardware preview (NVIDIA GPU if present) ------------------------------------
SMI=$(command -v nvidia-smi 2>/dev/null || true)
[ -z "$SMI" ] && [ -x /usr/lib/wsl/lib/nvidia-smi ] && SMI=/usr/lib/wsl/lib/nvidia-smi
if [ -n "$SMI" ]; then
  GPUS=$("$SMI" --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | paste -sd '; ' - || true)
  [ -n "$GPUS" ] && say "NVIDIA GPU detected: $GPUS"
fi

# ---- identity --------------------------------------------------------------------
TOKEN_HASH=$(sha256_hex "${MWSF_TOKEN:-}")
mkdir -p /etc/mws-fleet
printf '{"v":1,"id":"%s","name":"%s","mode":"%s","mac":"%s","user":"%s","token_hash":"%s","enrolled_at":%s}\n' \
  "$DEVICE_ID" "$DEVICE_NAME" "$CHOSEN_MODE" "$MWSF_MAC_NAME" "$USER_NAME" "$TOKEN_HASH" "$(date +%s)" > /etc/mws-fleet/device.json
chmod 644 /etc/mws-fleet/device.json

# ---- tell the Mac ----------------------------------------------------------------
if [ "$OS" = Darwin ]; then
  IPS=$(ifconfig 2>/dev/null | awk '/inet / && $2 !~ /^127\./ && $2 !~ /^169\.254\./ {print $2}')
  MACS=$(for i in $(ifconfig -l 2>/dev/null); do ifconfig "$i" 2>/dev/null | awk '/ether /{print $2}'; done | sort -u)
  OS_VERSION="macOS $(sw_vers -productVersion 2>/dev/null)"
  OS_ID=macos
else
  IPS=$(ip -o -4 addr show 2>/dev/null | awk '{split($4,a,"/"); print a[1]}' | grep -v -e '^127\.' -e '^169\.254\.' || hostname -I 2>/dev/null)
  MACS=$(for d in /sys/class/net/*; do n=${d##*/}; [ "$n" = lo ] && continue; [ "$(cat "$d/operstate" 2>/dev/null)" = up ] && cat "$d/address"; done 2>/dev/null | sort -u)
  OS_VERSION=$(. /etc/os-release 2>/dev/null && printf '%s' "${PRETTY_NAME:-Linux}" || echo Linux)
  OS_ID=linux
fi
json_list() { first=1; printf '['; for x in $1; do [ $first = 1 ] || printf ','; printf '"%s"' "$x"; first=0; done; printf ']'; }
HELLO=$(printf '{"token":"%s","device_id":"%s","name":"%s","mode":"%s","os":"%s","os_version":"%s","hostname":"%s","user":"%s","admin":%s,"ips":%s,"macs":%s,"host_key":"%s","device_pubkey":"%s"}' \
  "$MWSF_TOKEN" "$DEVICE_ID" "$DEVICE_NAME" "$CHOSEN_MODE" "$OS_ID" "$(printf '%s' "$OS_VERSION" | tr -d '"\\')" "$HOSTNAME_SHORT" "$USER_NAME" \
  "$([ $ADMIN = 1 ] && echo true || echo false)" "$(json_list "$IPS")" "$(json_list "$MACS")" "$HOST_KEY" "$DEVICE_PUBKEY")

post() {
  url=$1
  if command -v curl >/dev/null 2>&1; then
    curl -fsS -m 45 -H 'Content-Type: application/json' --data "$HELLO" "$url" >/dev/null 2>&1
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 45 -O /dev/null --header='Content-Type: application/json' --post-data="$HELLO" "$url" >/dev/null 2>&1
  else return 1; fi
}
TOLD=0
if [ -z "${MWSF_NO_CALLBACK:-}" ] && [ "${MWSF_MAC_PORT:-0}" -gt 0 ] 2>/dev/null; then
  for t in $MWSF_MAC_IPS $MWSF_MAC_MDNS; do
    if post "http://$t:$MWSF_MAC_PORT/f/$MWSF_TOKEN/hello"; then TOLD=1; break; fi
  done
fi

echo
echo "Done. This machine is ready for your Mac (no further permission prompts needed)."
if [ $TOLD = 1 ]; then
  echo "Connected! Your Mac registered this machine as '$DEVICE_NAME' ($CHOSEN_MODE)."
elif [ -z "${MWSF_NO_CALLBACK:-}" ]; then
  echo "When you are back on your Mac, run:"
  echo "    mws fleet discover"
  echo "  (or directly: mws fleet adopt $(echo "$IPS" | head -n1) --user $USER_NAME --name $DEVICE_NAME --mode $CHOSEN_MODE)"
fi
