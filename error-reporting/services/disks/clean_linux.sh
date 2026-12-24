#!/bin/sh
# Usage: clean_linux.sh clean [dry]; prints the same @ lines as clean_mac.sh.
# Plain sh, because a small box may only have busybox.
H="$HOME"
DRY=0; [ "${2:-}" = dry ] && DRY=1
if [ "$(id -u)" = 0 ]; then SUDO=""; elif sudo -n true 2>/dev/null; then SUDO="sudo -n"; else SUDO=none; fi

kb() { $ROOT du -sk "$@" 2>/dev/null | awk '{s+=$1} END {printf "%.0f\n", s}'; }
volume() { df -Pk / 2>/dev/null | awk 'NR==2 {printf "%.0f %.0f\n", $4*1024, $2*1024}'; }
freed() { [ "$1" -gt 0 ] && echo "@freed $(($1*1024)) $2"; return 0; }

drop() {
  what="$1"; shift
  for p in "$@"; do
    case "$p" in "$H"/?*) ;; *) echo "@note refused to touch $p"; return 0 ;; esac
  done
  n=$(kb "$@")
  [ "$n" -gt 0 ] || return 0
  [ "$DRY" = 1 ] || rm -rf "$@" 2>/dev/null
  freed "$n" "$what"
}

drop_old() {
  what="$1"; dir="$2"; days="$3"; keep=""
  # flock never changes a lock's time, so an old one may be held; deleting it lets a second run start.
  [ "$dir" = "$H/routine-logs" ] && keep='*.lock'
  [ -d "$dir" ] || return 0
  n=$($ROOT find "$dir" -type f ! -name "$keep" -mtime +"$days" -exec du -sk {} + 2>/dev/null | awk '{s+=$1} END {printf "%.0f\n", s}')
  [ "$n" -gt 0 ] || return 0
  if [ "$DRY" = 0 ]; then
    $ROOT find "$dir" -type f ! -name "$keep" -mtime +"$days" -delete 2>/dev/null
    $ROOT find "$dir" -mindepth 1 -type d -empty -delete 2>/dev/null
  fi
  freed "$n" "$what"
}

drop_over() {
  [ -d "$2" ] || return 0
  [ "$(kb "$2")" -gt $(($3*1024)) ] && drop "$1" "$2"
  return 0
}

ROOT=""
set -- $(volume)
echo "@before $1 $2"

# The package manager's downloads, packages nothing needs any more, and old journal entries.
if [ "$SUDO" != none ]; then
  ROOT="$SUDO"
  if command -v apt-get >/dev/null 2>&1; then
    n=$(kb /var/cache/apt)
    if [ "$DRY" = 0 ]; then
      $SUDO apt-get clean >/dev/null 2>&1
      freed "$((n - $(kb /var/cache/apt)))" "downloaded system packages"
      before=$(volume | cut -d' ' -f1)
      DEBIAN_FRONTEND=noninteractive $SUDO apt-get -y -qq autoremove --purge >/dev/null 2>&1
      after=$(volume | cut -d' ' -f1)
      [ "$after" -gt "$before" ] && echo "@freed $((after-before)) packages nothing uses any more"
    else
      freed "$n" "downloaded system packages"
    fi
  fi
  if command -v journalctl >/dev/null 2>&1 && [ -d /var/log/journal ]; then
    n=$(kb /var/log/journal)
    if [ "$DRY" = 0 ]; then
      $SUDO journalctl --vacuum-time=14d --vacuum-size=500M >/dev/null 2>&1
      freed "$((n - $(kb /var/log/journal)))" "system log entries older than two weeks"
    elif [ "$n" -gt 512000 ]; then
      freed "$((n-512000))" "system log entries older than two weeks"
    fi
  fi
  drop_old "old crash dumps" /var/crash 14
  drop_old "old crash dumps" /var/lib/systemd/coredump 14
  if command -v docker >/dev/null 2>&1 && [ "$DRY" = 0 ]; then
    before=$(volume | cut -d' ' -f1)
    $SUDO docker image prune -f >/dev/null 2>&1
    $SUDO docker builder prune -f --filter until=168h >/dev/null 2>&1
    after=$(volume | cut -d' ' -f1)
    [ "$after" -gt "$before" ] && echo "@freed $((after-before)) unused container images and build cache"
  fi
else
  echo "@note no passwordless sudo, so system caches were left"
fi
ROOT=""

drop_over "pip's download cache" "$H/.cache/pip" 300
drop_over "Go's build cache" "$H/.cache/go-build" 1024
drop_old "npm's one-off packages" "$H/.npm/_npx" 30
if [ -d "$H/.npm/_cacache" ]; then
  n=$(find "$H/.npm/_cacache/content-v2" -type f -mtime +30 -exec du -sk {} + 2>/dev/null | awk '{s+=$1} END {printf "%.0f\n", s}')
  if [ "$n" -gt 0 ]; then
    if [ "$DRY" = 0 ]; then
      find "$H/.npm/_cacache/content-v2" -type f -mtime +30 -delete 2>/dev/null
      command -v npm >/dev/null 2>&1 && npm cache verify >/dev/null 2>&1
    fi
    freed "$n" "npm downloads unused for a month"
  fi
fi
drop_old "Electron downloads" "$H/.cache/electron" 30
drop_old "old Claude logs" "$H/.cache/claude-cli-nodejs" 30
for root in "$H/.cache/ms-playwright"; do
  [ -d "$root" ] || continue
  for kind in $(ls "$root" 2>/dev/null | sed -n 's/-[0-9][0-9]*$//p' | sort -u); do
    for rev in $(ls "$root" | sed -n "s/^$kind-\([0-9][0-9]*\)$/\1/p" | sort -n | sed '$d'); do
      drop "old test browsers" "$root/$kind-$rev"
    done
  done
done
# Puppeteer keeps one folder per browser build: all but the newest of each go.
for kind in "$H"/.cache/puppeteer/*; do
  [ -d "$kind" ] || continue
  for d in $(ls -t "$kind" 2>/dev/null | sed 1d); do drop "old test browsers" "$kind/$d"; done
done

drop_old "routine logs older than two months" "$H/routine-logs" 60

set -- $(volume)
echo "@after $1 $2"
if [ "$2" -gt 0 ] && { [ $(($1*100/$2)) -lt 5 ] || { [ "$1" -lt 16106127360 ] && [ $(($1*100/$2)) -lt 10 ]; }; }; then
  du -xsk "$H"/* "$H"/.[!.]* 2>/dev/null | sort -rn | head -6 | awk '{k=$1; $1=""; sub(/^ /,""); printf "@big %.0f %s\n", k*1024, $0}'
fi
exit 0
