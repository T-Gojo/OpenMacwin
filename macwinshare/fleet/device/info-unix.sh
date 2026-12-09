#!/bin/sh
# MacWinShare Fleet: system report for a Linux or macOS device.
# Prints tab-separated records ("section<TAB>field...") that `mws fleet info`
# turns into the same JSON shape as the Windows report. Reads only.
LC_ALL=C; export LC_ALL
rec() { printf '%s' "$1"; shift; for f in "$@"; do printf '\t%s' "$(printf '%s' "$f" | tr '\t\n' '  ')"; done; printf '\n'; }
has() { command -v "$1" >/dev/null 2>&1; }
OS=$(uname -s)

if [ "$OS" = Darwin ]; then
  rec os family macos
  rec os name "macOS $(sw_vers -productVersion 2>/dev/null)"
  rec os build "$(sw_vers -buildVersion 2>/dev/null)"
  rec os arch "$(uname -m)"
  rec host model "$(sysctl -n hw.model 2>/dev/null)"
  rec host manufacturer Apple
  boot=$(sysctl -n kern.boottime 2>/dev/null | sed -E 's/^\{ sec = ([0-9]+),.*/\1/')
  [ -n "$boot" ] && rec host uptime_s $(( $(date +%s) - boot ))
  rec cpu name "$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
  rec cpu cores "$(sysctl -n hw.physicalcpu 2>/dev/null)"
  threads=$(sysctl -n hw.logicalcpu 2>/dev/null)
  rec cpu threads "$threads"
  load1=$(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}')
  total=$(sysctl -n hw.memsize 2>/dev/null)
  rec mem total_mb $(( total / 1048576 ))
  vm_stat 2>/dev/null | awk -v total="$total" '
    /page size of/ {ps=$8}
    /Pages active/ {a=$3} /Pages wired/ {w=$4} /occupied by compressor/ {c=$5}
    END {gsub(/\./,"",a); gsub(/\./,"",w); gsub(/\./,"",c); if (ps) printf "mem\tused_mb\t%d\n", (a+w+c)*ps/1048576}'
  system_profiler SPDisplaysDataType 2>/dev/null | awk -F': ' '
    /Chipset Model/ {if (n) print "gpu\t" n "\t" v "\t\t" m; n=$2; v="other"; m=""; if (n ~ /Apple/) v="apple"; if (n ~ /AMD|Radeon/) v="amd"; if (n ~ /Intel/) v="intel"; if (n ~ /NVIDIA/) v="nvidia"}
    /VRAM/ {m=$2; gsub(/[^0-9]/,"",m); if ($2 ~ /GB/) m=m*1024}
    END {if (n) print "gpu\t" n "\t" v "\t\t" m}'
  batt=$(pmset -g batt 2>/dev/null | grep -Eo '[0-9]+%;[^;]*' | head -n1)
  if [ -n "$batt" ]; then
    pct=${batt%%%*}
    case "$batt" in *discharging*) ch=false ;; *) ch=true ;; esac
    rec battery "$pct" "$ch"
  fi
  for i in $(ifconfig -l 2>/dev/null); do
    ip=$(ifconfig "$i" 2>/dev/null | awk '/inet / {print $2; exit}')
    [ -z "$ip" ] && continue
    case "$ip" in 127.*|169.254.*) continue ;; esac
    rec net "$i" "$ip" "$(ifconfig "$i" 2>/dev/null | awk '/ether / {print $2; exit}')"
  done
  ps -Aceo pcpu=,rss=,pid=,comm= -r 2>/dev/null | head -n 8 | awk '{c=$1; r=$2; p=$3; $1=$2=$3=""; sub(/^ +/,""); printf "top\t%s\t%s\t%s\t%d\n", $0, p, c, r/1024}'
else
  name=$( (. /etc/os-release 2>/dev/null && printf '%s' "${PRETTY_NAME:-}") )
  rec os family linux
  rec os name "${name:-Linux}"
  rec os build "$(uname -r)"
  rec os arch "$(uname -m)"
  rec host model "$(cat /sys/class/dmi/id/product_name 2>/dev/null)"
  rec host manufacturer "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)"
  rec host uptime_s "$(cut -d. -f1 /proc/uptime 2>/dev/null)"
  rec cpu name "$(grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2- | sed 's/^ *//')"
  cores=$(grep '^core id' /proc/cpuinfo 2>/dev/null | sort -u | wc -l)
  threads=$(grep -c '^processor' /proc/cpuinfo 2>/dev/null)
  sockets=$(grep '^physical id' /proc/cpuinfo 2>/dev/null | sort -u | wc -l)
  [ "${sockets:-0}" -gt 1 ] && cores=$(( cores * sockets ))
  [ "${cores:-0}" -gt 0 ] || cores=$threads
  rec cpu cores "$cores"
  rec cpu threads "$threads"
  load1=$(cut -d' ' -f1 /proc/loadavg 2>/dev/null)
  awk '/MemTotal/ {t=$2} /MemAvailable/ {a=$2} END {printf "mem\ttotal_mb\t%d\nmem\tused_mb\t%d\n", t/1024, (t-a)/1024}' /proc/meminfo 2>/dev/null
  if has lspci; then
    lspci 2>/dev/null | grep -Ei 'vga|3d controller|display controller' | while IFS= read -r l; do
      n=$(printf '%s' "$l" | cut -d: -f3- | sed 's/^ *//')
      v=other
      case "$n" in *NVIDIA*) v=nvidia ;; *AMD*|*ATI*|*Radeon*) v=amd ;; *Intel*) v=intel ;; esac
      rec gpu "$n" "$v" "" ""
    done
  fi
  for b in /sys/class/power_supply/BAT*; do
    [ -r "$b/capacity" ] || continue
    case "$(cat "$b/status" 2>/dev/null)" in Discharging) ch=false ;; *) ch=true ;; esac
    rec battery "$(cat "$b/capacity")" "$ch"
    break
  done
  if has ip; then
    ip -o -4 addr show 2>/dev/null | while read -r _ ifc _ cidr _; do
      a=${cidr%/*}
      case "$a" in 127.*|169.254.*) continue ;; esac
      rec net "$ifc" "$a" "$(cat "/sys/class/net/$ifc/address" 2>/dev/null)"
    done
  fi
  ps -eo pcpu=,rss=,pid=,comm= --sort=-pcpu 2>/dev/null | head -n 8 | awk '{printf "top\t%s\t%s\t%s\t%d\n", $4, $3, $1, $2/1024}'
fi

rec host hostname "$(hostname 2>/dev/null | cut -d. -f1)"
rec host user "$(id -un)"
if [ -n "${load1:-}" ] && [ "${threads:-0}" -gt 0 ]; then
  rec cpu load_pct "$(awk -v l="$load1" -v n="$threads" 'BEGIN {p=l/n*100; if (p>100) p=100; printf "%.0f", p}')"
fi
df -kP 2>/dev/null | awk 'NR>1 && $1 ~ /^\/dev\// && $6 !~ /^\/(System\/Volumes|private|Volumes\/Recovery|boot|snap)/ {printf "disk\t%s\t\t%.1f\t%.1f\n", $6, $2/1048576, $4/1048576}'

SMI=$(command -v nvidia-smi 2>/dev/null || true)
[ -z "$SMI" ] && [ -x /usr/lib/wsl/lib/nvidia-smi ] && SMI=/usr/lib/wsl/lib/nvidia-smi
if [ -n "$SMI" ]; then
  rec nv smi "$SMI"
  rec nv cuda "$("$SMI" 2>/dev/null | grep -Eo 'CUDA Version: *[0-9.]+' | grep -Eo '[0-9.]+$')"
  "$SMI" --query-gpu=index,name,uuid,driver_version,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits 2>/dev/null |
    awk -F', *' 'NF>=10 {printf "nvgpu"; for (i=1;i<=10;i++) printf "\t%s", $i; printf "\n"}'
  "$SMI" --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null |
    awk -F', *' 'NF>=4 {n=$3; sub(/.*\//,"",n); printf "nvproc\t%s\t%s\t%s\t%s\n", $1, $2, n, $4}'
fi

clt=1
[ "$OS" = Darwin ] && ! xcode-select -p >/dev/null 2>&1 && clt=0
for tool in python3 git nvcc docker node; do
  if has "$tool"; then
    # /usr/bin/python3 and git on a Mac without the developer tools only pop up an installer.
    case "$(command -v "$tool")" in /usr/bin/*) [ $clt = 1 ] || continue ;; esac
    v=$("$tool" --version 2>&1 | grep -E '[0-9]' | tail -n1)
    [ "$tool" = python3 ] && tool=python
    rec tool "$tool" "$v"
  fi
done
