#!/usr/bin/env bash
# Copy the files installed.tsv lists to the host, and say when the host has drifted from them.
#
#   deploy.sh check          what differs between this checkout and the Pi
#   deploy.sh push [file]    copy the tracked files across and restart what changed
#   deploy.sh diff <file>    the actual diff for one file, checkout against the host
#   deploy.sh units [push]   the systemd units, rendered for the host, against its own
# Sources are relative to error-reporting/. Config, state and ledgers on the host are left alone.
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../error-reporting" && pwd)

# The host is the profile's (host.ssh); SUNDAY_HOST names another for one run.
profile() {
  local reader
  for reader in "$HERE/constants/profiles/ProfileConfig.py" "$HOME/bin/owner_config.py"; do
    [ -f "$reader" ] && { python3 "$reader" get "$@"; return; }
  done
}
HOST=${SUNDAY_HOST:-$(profile host.ssh)}
if [ -z "$HOST" ]; then
  echo "deploy: no host - set host.ssh in the profile or SUNDAY_HOST" >&2
  exit 64
fi

# Every file this repository is the source of, and where it lives on the host, is a row of
# error-reporting/constants/routines/installed.tsv, the one list of what this repository puts on
# the Pi - the same list routine-install.sh reads hourly. Its two tab-separated columns are the
# repository path and the absolute path on the Pi; this script keeps them as `source|dest|unit`,
# with the source relative to error-reporting/ and the unit a push restarts named by UNITS_FOR_ERRORS
# just below. A file not on that list does not travel.
UNITS_FOR_ERRORS=error-reporter.service

MAP=$(awk -F'\t' -v u="$UNITS_FOR_ERRORS" '
  /^[[:space:]]*#/ || NF < 2 { next }
  {
    src = $1; sub(/^error-reporting\//, "", src)
    # installed.tsv writes the Pi path in full; this script keeps a path relative to the
    # account home, which is what ssh and scp start in.
    dest = $2; sub(/^\/home\/[^\/]+\//, "", dest)
    # The one unit a push restarts: the reporter service runs the files installed beside it.
    unit = (dest ~ /^error-reporter\//) ? u : ""
    print src "|" dest "|" unit
  }' "$(dirname "${BASH_SOURCE[0]}")/../error-reporting/constants/routines/installed.tsv")

rows() { echo "$MAP" | sed '/^[[:space:]]*$/d'; }

# The Pi's copy of every mapped file, hashed in one round trip rather than one
# ssh per file.
remote_hashes() {
  local paths=""
  while IFS='|' read -r src dest _; do
    [ -n "$src" ] || continue
    paths="$paths $(remote_path "$src" "$dest")"
  done < <(rows)
  # shellcheck disable=SC2086
  ssh -o ConnectTimeout=20 "$HOST" "md5sum $paths 2>/dev/null" 2>/dev/null
}

# ssh and scp start in the host's home, so `~/bin/` is just `bin/`. Paths stay
# relative to home: the remote shell never sees a `~` inside quotes.
remote_path() {
  local d="${2#\~/}"
  case "$d" in */) echo "$d$(basename "$1")" ;; *) echo "$d" ;; esac
}

# Remote paths go through the host's shell, so a row with a space or shell character is refused
# before any copy, rather than half-installed.
require_safe_map() {
  local bad
  bad=$(rows | sed 's/^\([^|]*|\)~\//\1/' | grep '[^A-Za-z0-9._/@+|-]')
  [ -z "$bad" ] && return 0
  echo "$bad" | while IFS= read -r row; do
    echo "deploy: refusing - map row '$row' has a space or shell character in a path; use only letters, digits and . _ / @ + -"
  done
  return 1
}

# The feed's routine list lives in ROUTINES in the service and in host.routines_feed on the host,
# which replaces the whole list when set, so the two can disagree even when every file matches.
FEED_SOURCE=services/errors/ServerFeedService.py
check_routines_feed() {
  local served status
  served=$(ssh -o ConnectTimeout=20 "$HOST" "python3 bin/owner_config.py get host.routines_feed" 2>/dev/null)
  status=$?
  if [ "$status" != 0 ]; then
    echo "  the Pi's profile could not be read, so its routine list is unchecked"
    return 1
  fi
  printf '%s' "$served" \
    | python3 "$(dirname "${BASH_SOURCE[0]}")/routines-feed-check.py" "$HERE/$FEED_SOURCE"
}

# With an argument, only the rows whose source contains it are checked.
cmd_check() {
  local want="${1:-}" hashes drift=0 missing=0
  hashes=$(remote_hashes)
  while IFS='|' read -r src dest unit; do
    [ -n "$src" ] || continue
    if [ -n "$want" ]; then case "$src" in *"$want"*) ;; *) continue ;; esac; fi
    local rp mine theirs
    rp=$(remote_path "$src" "$dest")
    mine=$(md5 -q "$HERE/$src" 2>/dev/null || md5sum "$HERE/$src" 2>/dev/null | cut -d' ' -f1)
    theirs=$(echo "$hashes" | awk -v p="$rp" '$2 == p {print $1}')
    if [ -z "$mine" ]; then
      printf "  %-56s not in this checkout\n" "$src"; drift=1
    elif [ -z "$theirs" ]; then
      printf "  %-56s not on the Pi\n" "$src"; missing=1
    elif [ "$mine" != "$theirs" ]; then
      printf "  %-56s DIFFERS\n" "$src"; drift=1
    fi
  done < <(rows)
  # A matching file is not a matching feed, so the routine list is compared whenever the file that
  # holds it is in scope. Its disagreement counts as drift: the Pi is serving something else.
  local feed=0
  case "$FEED_SOURCE" in *"$want"*) check_routines_feed || feed=1 ;; esac
  if [ "$drift" = 0 ] && [ "$missing" = 0 ] && [ "$feed" = 0 ]; then
    echo "deploy: the Pi matches this checkout"
    return 0
  fi
  [ "$missing" = 1 ] && echo "deploy: some files are not on the Pi yet - deploy.sh push puts them there"
  [ "$drift" = 1 ] && echo "deploy: the Pi and this checkout disagree - deploy.sh diff <file> reads one of them"
  return 1
}

# The loops below read the map on fd 3, never stdin: ssh reads stdin, and an
# ssh inside a `while read` loop on stdin swallows the rest of the map.
cmd_diff() {
  local want="$1" found=0
  while IFS='|' read -r src dest unit <&3; do
    [ -n "$src" ] || continue
    case "$src" in *"$want"*) ;; *) continue ;; esac
    found=1
    echo "=== $src"
    ssh -o ConnectTimeout=20 "$HOST" "cat '$(remote_path "$src" "$dest")'" 2>/dev/null \
      | diff -u - "$HERE/$src" | sed 's/^--- -/--- the Pi/;s|^+++ .*|+++ this checkout|'
  done 3< <(rows)
  [ "$found" = 1 ] || { echo "deploy: nothing in the map matches '$want'"; return 1; }
}

cmd_push() {
  local want="${1:-}" units="" pushed=0 installed="" paths=""
  # grep reads all its input (no -q), so cut is never cut off and pipefail holds.
  if [ -n "$want" ] && ! rows | cut -d'|' -f1 | grep -F -- "$want" >/dev/null; then
    echo "deploy: nothing in the map matches '$want'"; return 1
  fi
  while IFS='|' read -r src dest unit <&3; do
    [ -n "$src" ] || continue
    if [ -n "$want" ]; then case "$src" in *"$want"*) ;; *) continue ;; esac; fi
    [ -f "$HERE/$src" ] || { echo "  $src is not in this checkout, skipped"; continue; }
    # Copy to a hidden name, then rename over the live file, so readers never see half a file.
    # A file already on the Pi keeps its mode; only a new one takes the checkout's.
    local rp tmp mode
    rp=$(remote_path "$src" "$dest")
    tmp="$(dirname "$rp")/.$(basename "$rp").deploy-tmp"
    mode=644; [ -x "$HERE/$src" ] && mode=755
    if scp -q "$HERE/$src" "$HOST:$tmp" \
       && ssh -o ConnectTimeout=20 "$HOST" "if [ -e '$rp' ] || [ -L '$rp' ]; then m=\$(stat -L -c %a '$rp') || exit 1; else m=$mode; fi
            chmod \"\$m\" '$tmp' && mv -f '$tmp' '$rp'"; then
      printf "  %-56s -> %s\n" "$src" "$dest"
      pushed=$((pushed + 1))
      installed="$installed$src|$rp"$'\n'; paths="$paths '$rp'"
      [ -n "$unit" ] && case " $units " in *" $unit "*) ;; *) units="$units $unit" ;; esac
    else
      ssh -o ConnectTimeout=20 "$HOST" "rm -f '$tmp'" 2>/dev/null
      echo "  $src FAILED to copy"; return 1
    fi
  done 3< <(rows)
  echo "deploy: $pushed file(s) copied"
  # Read every installed file back by sha256 before restarting anything.
  local theirs="" mine got matching=0
  [ "$pushed" -gt 0 ] && theirs=$(ssh -o ConnectTimeout=20 "$HOST" "sha256sum $paths 2>/dev/null" 2>/dev/null)
  while IFS='|' read -r src rp; do
    [ -n "$src" ] || continue
    mine=$({ sha256sum "$HERE/$src" 2>/dev/null || shasum -a 256 "$HERE/$src"; } | cut -d' ' -f1)
    got=$(echo "$theirs" | awk -v p="$rp" '$2 == p {print $1}')
    if [ "$mine" = "$got" ]; then matching=$((matching + 1))
    else printf "  %-56s DIFFERS after install\n" "$src"; fi
  done <<< "$installed"
  echo "deploy: installed $pushed, matching $matching"
  [ "$matching" = "$pushed" ] || return 1
  for unit in $units; do
    echo "  restarting $unit"
    ssh -o ConnectTimeout=20 "$HOST" "sudo systemctl restart $unit" || return 1
  done
  [ -n "$units" ] && sleep 8
  for unit in $units; do
    printf "  %s: %s\n" "$unit" "$(ssh -o ConnectTimeout=20 "$HOST" "systemctl is-active $unit")"
  done
  cmd_check "$want"
}

# Unit files are templates: @USER@ and @HOME@ are filled from the host. `units` compares them
# with /etc/systemd/system; `units push` installs the ones that differ and reloads systemd.
render_units() {
  local account home
  account=$(ssh -o ConnectTimeout=20 "$HOST" 'id -un') || return 1
  home=$(ssh -o ConnectTimeout=20 "$HOST" 'echo "$HOME"') || return 1
  RENDERED=$(mktemp -d)
  for unit in "$HERE"/services/*/*.service "$HERE"/services/*/*.timer; do
    [ -f "$unit" ] || continue
    sed -e "s|@USER@|$account|g" -e "s|@HOME@|$home|g" "$unit" > "$RENDERED/$(basename "$unit")"
  done
}

cmd_units() {
  local install="${1:-}" differ=0 name theirs mine
  render_units || { echo "deploy: the host did not answer"; return 1; }
  for unit in "$RENDERED"/*; do
    name=$(basename "$unit")
    mine=$(md5 -q "$unit" 2>/dev/null || md5sum "$unit" | cut -d' ' -f1)
    theirs=$(ssh -o ConnectTimeout=20 "$HOST" "md5sum /etc/systemd/system/$name 2>/dev/null" | cut -d' ' -f1)
    [ "$mine" = "$theirs" ] && continue
    differ=1
    printf "  %-40s %s\n" "$name" "${theirs:+DIFFERS}${theirs:-not installed}"
    if [ "$install" = push ]; then
      scp -q "$unit" "$HOST:/tmp/$name" && ssh "$HOST" "sudo install -m644 /tmp/$name /etc/systemd/system/$name && rm -f /tmp/$name" \
        || { echo "  $name FAILED to install"; rm -rf "$RENDERED"; return 1; }
    fi
  done
  if [ "$install" = push ] && [ "$differ" = 1 ]; then
    ssh "$HOST" 'sudo systemctl daemon-reload' && echo "deploy: units installed, systemd reloaded"
  fi
  rm -rf "$RENDERED"
  [ "$differ" = 0 ] && echo "deploy: every unit on the host matches what this checkout renders"
  [ "$install" = push ] || return "$differ"
}

# A push installs what the Pi runs, so it must come from a clean checkout at origin/main.
# `check` and `diff` only read, so they work from anywhere.
require_release() {
  local root head main
  root=$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null) \
    || { echo "deploy: refusing to push - $HERE is not in a git checkout"; return 1; }
  git -C "$root" fetch -q origin main 2>/dev/null \
    || { echo "deploy: refusing to push - could not fetch origin"; return 1; }
  if [ -n "$(git -C "$root" status --porcelain)" ]; then
    echo "deploy: refusing to push - this checkout has uncommitted or untracked files"; return 1
  fi
  head=$(git -C "$root" rev-parse HEAD); main=$(git -C "$root" rev-parse origin/main)
  [ "$head" = "$main" ] \
    || { echo "deploy: refusing to push - this checkout is at ${head:0:7}, not origin/main (${main:0:7})"; return 1; }
}

case "${1:-check}" in
  check) require_safe_map && cmd_check ;;
  push)  require_safe_map && require_release && cmd_push "${2:-}" ;;
  units) { [ "${2:-}" != push ] || require_release; } && cmd_units "${2:-}" ;;
  diff)  [ -n "${2:-}" ] || { echo "deploy.sh diff <file>"; exit 1; }; require_safe_map && cmd_diff "$2" ;;
  *) sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
