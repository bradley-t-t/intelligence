#!/bin/bash
# Puts the Pi's copy of every file this repository owns in step with origin/main.
#
# Each routine on the Pi reads its prompt and its scripts from a local directory, not from a
# checkout, so a change landed here used to reach the running machine only when somebody
# remembered to copy it. Nothing said when they forgot: the pull request was green, the ticket
# was closed, and the next scheduled turn went on reading yesterday's instructions.
#
# The pairs live in error-reporting/constants/routines/installed.tsv. routine-run.py calls
# `install` at the start of every routine, so the door is the place the check happens and there
# is no extra schedule to go quietly missing. A fetch is made at most once every
# ROUTINE_INSTALL_FETCH_EVERY seconds however many routines start in that window.
#
# A fetch that fails is not fatal. GitHub being unreachable must not stop every routine on the
# machine, so the run goes on against the checkout already here and the log says the copy is old.
#
# Anything it overwrites is kept under ~/Archives/routine-install/<date>/ first, so a file edited
# on the Pi by hand is recoverable. The repository is the source of truth: an edit that is only
# here is replaced the next time a routine starts.
#
#   routine-install.sh install    copy every file whose content differs (the default)
#   routine-install.sh check      list the files that differ and exit 1; writes nothing
#   routine-install.sh show       print every pair and whether it is in step
#   routine-install.sh manifest   check the list itself against the repository; writes nothing
#
# --no-fetch compares against the checkout as it stands, with no network call. --now makes the
# fetch happen whatever the wait between fetches says, for a caller that already knows a file it
# needs is not on this machine.
set -uo pipefail

REPO_URL=${ROUTINE_INSTALL_REPO:-https://github.com/bradley-t-t/intelligence.git}
BASE=${ROUTINE_INSTALL_BASE:-$HOME/routine-install}
CHECKOUT=$BASE/intelligence
STAMP=$BASE/last-fetch
LOG=${ROUTINE_INSTALL_LOG:-$HOME/routine-logs/routine-install.log}
ARCHIVE=$HOME/Archives/routine-install
MANIFEST=error-reporting/constants/routines/installed.tsv
FETCH_EVERY=${ROUTINE_INSTALL_FETCH_EVERY:-300}
FETCH_TIMEOUT=${ROUTINE_INSTALL_FETCH_TIMEOUT:-45}

MODE=install
FETCH=yes
NOW=no
for arg in "$@"; do
  case $arg in
    install|check|show|manifest) MODE=$arg ;;
    --no-fetch) FETCH=no ;;
    --now) NOW=yes ;;
    *) echo "routine-install: unknown argument $arg" >&2; exit 2 ;;
  esac
done

# `manifest` checks the list itself against the repository, and is the check at the door. A source
# file renamed or deleted without its line being changed stops being installed, and an install run
# only notes that to a log and carries on by design, so without this nothing fails until a routine
# on the Pi reads a file that main quietly stopped filling. It writes nothing, makes no network
# call and takes no lock, so a pull request can run it on a plain checkout.
if [ "$MODE" = manifest ]; then
  here=$(cd "$(dirname "$0")" && pwd)
  root=$(cd "$here/../../.." 2>/dev/null && pwd || echo "$here")
  [ -f "$root/$MANIFEST" ] || root=$CHECKOUT
  if [ ! -f "$root/$MANIFEST" ]; then
    echo "routine-install: no $MANIFEST to check, here or in $CHECKOUT" >&2
    exit 1
  fi
  bad=0
  pairs=0
  line=0
  targets=
  while IFS= read -r raw || [ -n "$raw" ]; do
    line=$((line + 1))
    case $raw in ''|'#'*) continue ;; esac
    fields=$(printf '%s' "$raw" | awk -F'\t' '{print NF}')
    source=$(printf '%s' "$raw" | cut -f1)
    target=$(printf '%s' "$raw" | cut -f2)
    if [ "$fields" != 2 ] || [ -z "$source" ] || [ -z "$target" ]; then
      echo "malformed line $line is not one repository path, one tab and one path on the Pi"
      bad=$((bad + 1))
      continue
    fi
    pairs=$((pairs + 1))
    case $target in
      /*) ;;
      *) echo "relative  line $line installs at $target, which is not an absolute path"
         bad=$((bad + 1)) ;;
    esac
    if [ ! -f "$root/$source" ]; then
      echo "missing   line $line names $source, which this repository does not have"
      bad=$((bad + 1))
    elif case $source in *.sh) true ;; *) false ;; esac && [ ! -x "$root/$source" ]; then
      # The install copies the repository's mode, so a script committed without it lands unrunnable.
      echo "noexec    line $line names $source, which is not committed as executable"
      bad=$((bad + 1))
    fi
    targets="$targets$target
"
  done < "$root/$MANIFEST"
  while IFS= read -r twice; do
    [ -n "$twice" ] || continue
    echo "twice     $twice is installed by more than one line, so which file lands there is undefined"
    bad=$((bad + 1))
  done <<EOF
$(printf '%s' "$targets" | grep -v '^$' | sort | uniq -d)
EOF
  # A routine that gains a file used to get no question about it: the file landed on main and the
  # Pi kept running without it, or with the copy someone made by hand once. So every file in a
  # folder this list installs from must be on it or on not-installed.tsv with a reason, a row of
  # deploy.map must also be a line here so nothing is copied only by hand, and a reason is refused
  # for a file an installed file names, because a routine reads that file.
  found=$(python3 - "$root" "$MANIFEST" <<'PY'
import os, re, subprocess, sys
root, manifest = sys.argv[1], sys.argv[2]
def rows(path, sep):
    try:
        lines = open(os.path.join(root, path)).read().splitlines()
    except OSError:
        return []
    return [line.split(sep) for line in lines if line.strip() and not line.lstrip().startswith("#")]
pairs = [r for r in rows(manifest, "\t") if len(r) == 2]
installed = {s for s, _ in pairs}
targets = {t for _, t in pairs}
kept_off = {r[0]: r[1] if len(r) > 1 else "" for r in rows(os.path.join(os.path.dirname(manifest), "not-installed.tsv"), "\t")}
listed = subprocess.run(["git", "-C", root, "ls-files"], capture_output=True, text=True).stdout.split()
if not listed:
    listed = [os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) if "/.git" not in d for f in fs]
folders = {os.path.dirname(s) for s in installed}
for path in sorted(listed):
    if os.path.dirname(path) in folders and path not in installed and path not in kept_off:
        print("unlisted  %s sits beside files the Pi runs; add its line to installed.tsv, or to not-installed.tsv with why" % path)
for path, why in sorted(kept_off.items()):
    if path in installed:
        print("both      %s is on installed.tsv and not-installed.tsv" % path)
    elif path not in listed:
        print("gone      not-installed.tsv names %s, which this repository does not have" % path)
    elif not why.strip():
        print("noreason  not-installed.tsv gives no reason for %s" % path)
names = {os.path.basename(p): p for p in kept_off if p in listed}
for source in sorted(installed):
    try:
        text = open(os.path.join(root, source), errors="ignore").read()
    except OSError:
        continue
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "//")):
            continue
        for name, path in names.items():
            # A name written after its repository folder is read from a checkout, not the Pi.
            if os.path.dirname(path) == os.path.dirname(source) and re.search(
                    r"(?<![\w.-])%s(?![\w-])" % re.escape(name),
                    line.replace(os.path.dirname(path).split("/", 1)[-1] + "/" + name, "")):
                print("needed    %s names %s, which not-installed.tsv keeps off the Pi" % (source, path))
                names.pop(name)
                break
for row in rows("deploy/deploy.map", "|"):
    if len(row) < 2:
        continue
    source, dest = "error-reporting/" + row[0], row[1][2:] if row[1].startswith("~/") else row[1]
    if dest.endswith("/"):
        dest += os.path.basename(source)
    if not any(t.endswith("/" + dest) for s, t in pairs if s == source):
        print("handcopy  deploy.map installs %s at ~/%s with no line here, so only a hand copy updates it" % (source, dest))
# A unit enabled at boot is a way into the Pi, and Device Guard raises any it does not find in its
# reviewed copy, so a unit file that can be enabled lands with its name there or stays a finding.
reviewed_units = {r[0].strip() for r in rows("error-reporting/constants/devices/units.pi", "\t")}
for path in sorted(listed):
    if path.endswith((".service", ".timer")) and path.startswith("error-reporting/"):
        try:
            text = open(os.path.join(root, path), errors="ignore").read()
        except OSError:
            continue
        if re.search(r"^\[Install\]", text, re.M) and os.path.basename(path) not in reviewed_units:
            print("unreviewed %s can be enabled at boot; add its name to error-reporting/constants/devices/units.pi" % path)
PY
)
  if [ -n "$found" ]; then
    printf '%s\n' "$found"
    bad=$((bad + $(printf '%s\n' "$found" | wc -l)))
  fi
  echo "$pairs pair(s) checked, $bad problem(s)"
  [ "$bad" -eq 0 ] || exit 1
  exit 0
fi

mkdir -p "$BASE" "$(dirname "$LOG")" 2>/dev/null

note() { printf '%s routine-install: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >> "$LOG"; }

# One installer at a time. Several cron lines start in the same second, so without this they race
# on the same file: each writes the copy the other is moving into place, and a half-written script
# can land. A run that cannot take the lock does nothing, because the run holding it is already
# doing this run's work.
if [ "${ROUTINE_INSTALL_HOLDS_LOCK:-}" != yes ]; then
  export ROUTINE_INSTALL_HOLDS_LOCK=yes
  flock -w 30 -E 75 "$BASE/lock" "$0" "$@"
  code=$?
  if [ "$code" = 75 ]; then
    note "another run holds the lock, so this one left the files to it"
    exit 0
  fi
  exit "$code"
fi

# A fetch only when the last one is older than FETCH_EVERY, so a routine that starts every
# minute costs nothing. Clone first when there is no checkout yet.
refresh() {
  [ "$FETCH" = yes ] || return 0
  if [ ! -d "$CHECKOUT/.git" ]; then
    rm -rf "$CHECKOUT"
    if ! timeout "$FETCH_TIMEOUT" git clone -q --depth 1 "$REPO_URL" "$CHECKOUT" 2>>"$LOG"; then
      note "could not clone the repository; nothing can be installed yet"
      return 1
    fi
    date +%s > "$STAMP"
    return 0
  fi
  local last=0 now
  [ -f "$STAMP" ] && last=$(cat "$STAMP" 2>/dev/null || echo 0)
  now=$(date +%s)
  if [ "$NOW" != yes ] && [ $((now - last)) -lt "$FETCH_EVERY" ]; then
    return 0
  fi
  # --now: the caller is about to run a file this machine does not have, and a copy that is absent
  # is not the stale copy this wait was a fair trade for. See install_from_main in
  # RoutineRunService.py, which is what passes it.
  if [ "$NOW" = yes ] && [ $((now - last)) -lt "$FETCH_EVERY" ]; then
    note "fetching $((now - last))s after the last one, inside the usual ${FETCH_EVERY}s wait, because the run starting needs a file this machine does not have"
  fi
  if timeout "$FETCH_TIMEOUT" git -C "$CHECKOUT" fetch -q --depth 1 origin main 2>>"$LOG" \
    && git -C "$CHECKOUT" reset -q --hard FETCH_HEAD 2>>"$LOG"; then
    date +%s > "$STAMP"
  else
    note "could not reach the repository; comparing against the copy already here"
  fi
  return 0
}

refresh || { [ "$MODE" = install ] && exit 0; exit 1; }

if [ ! -f "$CHECKOUT/$MANIFEST" ]; then
  note "no list of installed files in the checkout, so nothing was compared"
  [ "$MODE" = install ] && exit 0
  exit 1
fi

differ=0
changed=0
while IFS=$'\t' read -r source target; do
  case $source in ''|'#'*) continue ;; esac
  [ -n "${target:-}" ] || continue
  from=$CHECKOUT/$source
  if [ ! -f "$from" ]; then
    note "$source is in the list but not in the repository"
    differ=$((differ + 1))
    continue
  fi
  if cmp -s "$from" "$target"; then
    # Matching bytes are not the whole of being in step. An install copies the repository's mode
    # along with the content, so a mode put right in the repository on its own - a run script
    # committed executable at last - changes no byte and never reaches the Pi, and the comparison
    # above calls the file in step while the copy here cannot be run. That is how ship-janitor
    # sat unrunnable with `check` reporting nothing to do: flock exited 69 on Permission denied
    # every night while the repository and the Pi were, by content, identical.
    want=$(stat -c '%a' "$from" 2>/dev/null)
    have=$(stat -c '%a' "$target" 2>/dev/null)
    if [ -z "$want" ] || [ "$want" = "$have" ]; then
      [ "$MODE" = show ] && printf 'in step   %s\n' "$target"
      continue
    fi
    differ=$((differ + 1))
    case $MODE in
      check|show) printf 'mode      %s is %s where the repository says %s\n' "$target" "$have" "$want" ;;
      install)
        # A chmod, not a copy: the bytes already match, so there is nothing to write, and changing
        # the mode of a script a routine is part way through leaves its bytes and its inode alone,
        # where replacing the file under it does not.
        if chmod "$want" "$target" 2>>"$LOG"; then
          note "set $target to $want, the mode the repository has"
          changed=$((changed + 1))
          differ=$((differ - 1))
        else
          note "could not set $target to $want"
        fi
        ;;
    esac
    continue
  fi
  differ=$((differ + 1))
  case $MODE in
    check) printf 'differs   %s\n' "$target" ;;
    show)  printf 'differs   %s\n' "$target" ;;
    install)
      mkdir -p "$(dirname "$target")" 2>/dev/null
      new=$target.routine-install.$$
      if [ -f "$target" ]; then
        keep=$ARCHIVE/$(date -u '+%Y-%m-%d')/$(basename "$target")
        mkdir -p "$(dirname "$keep")" 2>/dev/null && cp -p "$target" "$keep" 2>/dev/null
      fi
      if cp "$from" "$new" 2>>"$LOG" \
        && chmod "$(stat -c '%a' "$from")" "$new" 2>>"$LOG" \
        && mv "$new" "$target" 2>>"$LOG"; then
        note "installed $source at $target"
        changed=$((changed + 1))
        differ=$((differ - 1))
      else
        rm -f "$new" 2>/dev/null
        note "could not install $source at $target"
      fi
      ;;
  esac
done < "$CHECKOUT/$MANIFEST"

case $MODE in
  install)
    [ "$changed" -gt 0 ] && note "$changed file(s) brought up to date"
    [ "$differ" -gt 0 ] && note "$differ file(s) still differ from the repository"
    # The door never stops a routine over its own housekeeping.
    exit 0
    ;;
  check)
    echo "$differ file(s) differ from the repository"
    [ "$differ" -eq 0 ] || exit 1
    ;;
  show)
    echo "$differ file(s) differ from the repository"
    ;;
esac
exit 0
