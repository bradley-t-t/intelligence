#!/bin/bash
# Puts the Pi's copy of every file in constants/routines/installed.tsv, and every systemd unit under
# services/, in step with origin/main.
# Run by routine-run.py as each routine starts; one fetch per ROUTINE_INSTALL_FETCH_EVERY seconds.

# A failed fetch is not fatal: routines run on the checkout here. Overwritten files are kept under
# ~/Archives/routine-install/<date>/ first; a hand edit on the Pi is replaced at the next start.

# A file under ~/.config/owner/intelligence at a repository path is that file's private twin. It is laid
# over the repository's copy before the compare, and a source only the private folder has installs from there.

# Modes: install (default, copy what differs), check (list, exit 1), show (every pair), manifest
# (check the list). Only install writes. --no-fetch skips the network; --now fetches regardless.
set -uo pipefail

REPO_URL=${ROUTINE_INSTALL_REPO:-https://github.com/bradley-t-t/intelligence.git}
BASE=${ROUTINE_INSTALL_BASE:-$HOME/routine-install}
CHECKOUT=$BASE/intelligence
STAMP=$BASE/last-fetch
LOG=${ROUTINE_INSTALL_LOG:-$HOME/routine-logs/routine-install.log}
ARCHIVE=$HOME/Archives/routine-install
MANIFEST=error-reporting/constants/routines/installed.tsv
PRIVATE=${ROUTINE_INSTALL_PRIVATE:-$HOME/.config/owner/intelligence}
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

# `manifest` is the pull request check: an install only logs a renamed or deleted source, so this
# fails instead. No writes, network or lock, so it runs on a plain checkout.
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
  # Every file beside installed ones is on this list or on not-installed.tsv with a reason, and a
  # file an installed file names cannot be kept off.
  found=$(python3 - "$root" "$MANIFEST" <<'PY'
import json, os, re, subprocess, sys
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
# Refused at the door, because the nightly review only counts lines and cannot stop a change. The caps
# are written as installed paths, which installed.tsv maps to files here. CAPS in
# RoutineReviewReleaseService.py and the caps line in routine-review.prompt.txt hold the same three
# figures, so all of them change together.
for installed_path, cap in (("/bin/ship-watch.py", 470), ("/ship/ship-janitor.py", 540), ("/ship/SHIP.md", 100)):
    source = next((s for s, t in pairs if t.endswith(installed_path)), None)
    if not source:
        print("nocap     no line installs %s, so its line cap checks nothing" % installed_path)
        continue
    try:
        held = len(open(os.path.join(root, source)).read().splitlines())
    except OSError:
        continue
    if held > cap:
        print("overcap   %s is %d lines, over its cap of %d; cut it before adding to it, or move the cap here and in the review, and say why" % (source, held, cap))

# A LaunchAgent or scheduled task offbox.json watches on the Mac or the PC is one of the owner's own jobs,
# and Device Guard raises any it does not find in jobs.offpi, so the job lands with its line there.
reviewed_jobs = open(os.path.join(root, "error-reporting/constants/devices/jobs.offpi")).read()
for job in json.load(open(os.path.join(root, "error-reporting/constants/routines/offbox.json"))):
    named = re.search(r"launchctl list (\S+)|/tn \"([^\"]+)\"", job.get("command", ""))
    if named and (named.group(1) or named.group(2)) not in reviewed_jobs:
        print("unreviewed offbox.json %s names a job Device Guard will raise; add its lines to error-reporting/constants/devices/jobs.offpi" % job["id"])

# The same for a task or LaunchAgent this repository's own code registers, which offbox.json may not watch. A file
# that unregisters its task again leaves nothing behind. A name this cannot read is a problem too.
found = subprocess.run(["git", "-C", root, "grep", "-lIE", "Register-ScheduledTask|LaunchAgents/[$]LABEL", "--",
                        "*.py", "*.ps1", "*.sh", ":!error-reporting/services/devices", ":!*/routine-install.sh"],
                       capture_output=True, text=True).stdout.split("\n")
for path in filter(None, found):
    text = open(os.path.join(root, path)).read()
    if "Unregister-ScheduledTask" in text:
        continue
    name = re.search(r"^(?:TASK|LABEL|\$name)\s*=\s*['\"]?([^'\"\n]+)", text, re.M)
    if not name or not re.search(r"\t(?:\\|\S*/)?%s(?:\.plist)? -> " % re.escape(name.group(1)), reviewed_jobs):
        print("unreviewed %s registers %s, which Device Guard will raise; add its line to error-reporting/constants/devices/jobs.offpi" % (
            path, name.group(1) if name else "a job whose TASK, LABEL or $name line cannot be read"))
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

# One installer at a time: cron lines starting in the same second would race and land a
# half-written script. An install that misses the lock does nothing; the holder does its work.
# check and show have a caller waiting on their count (Job Watch), so they wait out an install,
# which fetches and copies for up to a minute, and say so when they still miss rather than exit 0
# with nothing printed.
if [ "${ROUTINE_INSTALL_HOLDS_LOCK:-}" != yes ]; then
  export ROUTINE_INSTALL_HOLDS_LOCK=yes
  wait_for=30
  case $MODE in check|show) wait_for=120 ;; esac
  flock -w "$wait_for" -E 75 "$BASE/lock" "$0" "$@"
  code=$?
  if [ "$code" = 75 ]; then
    if [ "$MODE" = install ]; then
      note "another run holds the lock, so this one left the files to it"
      exit 0
    fi
    echo "routine-install: another run held the lock for over ${wait_for}s, so nothing was compared" >&2
    exit 75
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
  # --now: the caller needs a file this machine lacks (install_from_main in RoutineRunService.py).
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

MERGED=$(mktemp -d) || exit 1
trap 'rm -rf "$MERGED"' EXIT

# Prints the file to install for a repository path: the checkout's, the private one where the
# repository has none, or the two together. Prints nothing and fails when neither or no merge exists.
origin() {
  local public=$CHECKOUT/$1 own=$PRIVATE/$1 both
  [ -f "$own" ] || { [ -f "$public" ] && printf '%s' "$public"; return; }
  [ -f "$public" ] || { printf '%s' "$own"; return; }
  both=$MERGED/$1
  mkdir -p "$(dirname "$both")"
  python3 "$CHECKOUT/error-reporting/constants/profiles/ProfileConfig.py" overlay "$public" "$1" > "$both" 2>>"$LOG" \
    && chmod --reference="$public" "$both" && printf '%s' "$both"
}

LIST=$(origin "$MANIFEST") || { note "the private list could not be laid over the installed files"; LIST=$CHECKOUT/$MANIFEST; }

differ=0
changed=0
while IFS=$'\t' read -r source target; do
  case $source in ''|'#'*) continue ;; esac
  [ -n "${target:-}" ] || continue
  if ! from=$(origin "$source") || [ -z "$from" ]; then
    note "$source is in the list but not in the repository, or its private part does not fit it"
    differ=$((differ + 1))
    continue
  fi
  if cmp -s "$from" "$target"; then
    # Compare modes too: an install copies the mode, and a mode-only change in the repository
    # alters no byte, so a script could stay unrunnable here while `check` saw nothing.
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
        # A chmod, not a copy: it leaves the inode of a script a routine is running alone.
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
done < "$LIST"

# Systemd units: every services/*/*.service and *.timer on main, with @USER@ and @HOME@ filled in
# for this account the way deploy.sh renders them, against /etc/systemd/system. A unit that
# differs or is missing is installed (installing does not enable it), systemd is reloaded, and a
# changed timer or long-running service is restarted so a new schedule or command takes effect.
# A oneshot service is left to pick the change up at its next start, since restarting one could
# end a run that is under way, this installer's own included. Counted with the files above, so
# `check` and Job Watch's hourly install check see a unit out of step.
UNIT_DIR=${ROUTINE_INSTALL_UNIT_DIR:-/etc/systemd/system}
reload=0
restart=""
if [ -d "$UNIT_DIR" ] && command -v systemctl >/dev/null 2>&1; then
  account=$(id -un)
  for unit in "$CHECKOUT"/error-reporting/services/*/*.service "$CHECKOUT"/error-reporting/services/*/*.timer; do
    [ -f "$unit" ] || continue
    name=$(basename "$unit")
    target=$UNIT_DIR/$name
    rendered=$(sed -e "s|@USER@|$account|g" -e "s|@HOME@|$HOME|g" "$unit")
    if [ -f "$target" ] && [ "$rendered" = "$(cat "$target" 2>/dev/null)" ]; then
      [ "$MODE" = show ] && printf 'in step   %s\n' "$target"
      continue
    fi
    differ=$((differ + 1))
    case $MODE in
      check|show) printf 'differs   %s\n' "$target" ;;
      install)
        if [ -f "$target" ]; then
          keep=$ARCHIVE/$(date -u '+%Y-%m-%d')/$name
          mkdir -p "$(dirname "$keep")" 2>/dev/null && cp -p "$target" "$keep" 2>/dev/null
        fi
        new=$BASE/$name.routine-install.$$
        if printf '%s\n' "$rendered" > "$new" && sudo -n install -m644 "$new" "$target" 2>>"$LOG"; then
          note "installed unit $name at $target"
          changed=$((changed + 1))
          differ=$((differ - 1))
          reload=1
          case $name in
            *.timer) restart="$restart $name" ;;
            *) [ "$(systemctl show -p Type --value "$name" 2>/dev/null)" = oneshot ] || restart="$restart $name" ;;
          esac
        else
          note "could not install unit $name at $target"
        fi
        rm -f "$new" 2>/dev/null
        ;;
    esac
  done
  if [ "$reload" = 1 ]; then
    if sudo -n systemctl daemon-reload 2>>"$LOG"; then
      note "systemd reloaded after a unit changed"
      for name in $restart; do
        sudo -n systemctl try-restart "$name" 2>>"$LOG" \
          && note "restarted $name so its new unit takes effect" \
          || note "could not install unit $name: the restart that applies it failed"
      done
    else
      note "could not install unit changes: systemd did not reload, so the old units still run"
    fi
  fi
fi

# Files a landed change took off the list. $BASE/installed-targets holds the paths the last install
# laid down; one no longer on the list but still here moves under ~/Archives/routine-install/<date>/
# dropped/ at its path below $HOME, so a removal leaves nothing behind. `check` and `show` count it.
# A list that shrank by more than DROP_LIMIT at once is reported and left alone, since that is more
# likely a broken list than a cleanup.
TARGETS=$BASE/installed-targets
DROP_LIMIT=${ROUTINE_INSTALL_DROP_LIMIT:-25}
hold=0
stuck=
current=$(awk -F'\t' '$1 !~ /^#/ && $1 != "" && $2 != "" {print $2}' "$LIST" | sort -u)
if [ -n "$current" ]; then
  if [ -f "$TARGETS" ]; then
    dropped=$(comm -23 <(sort -u "$TARGETS") <(printf '%s\n' "$current"))
    gone=0
    [ -n "$dropped" ] && gone=$(printf '%s\n' "$dropped" | wc -l)
    if [ "$gone" -gt "$DROP_LIMIT" ]; then
      note "$gone file(s) left the list at once, more than $DROP_LIMIT, so none was moved; check installed.tsv"
      dropped=
      hold=1
    fi
    while IFS= read -r old; do
      [ -n "$old" ] && [ -f "$old" ] || continue
      differ=$((differ + 1))
      case $MODE in
        check|show) printf 'dropped   %s is no longer on the list but is still here\n' "$old" ;;
        install)
          keep=$ARCHIVE/$(date -u '+%Y-%m-%d')/dropped/${old#"$HOME"/}
          if mkdir -p "$(dirname "$keep")" 2>>"$LOG" && mv "$old" "$keep" 2>>"$LOG"; then
            note "moved $old to $keep, since the list no longer installs it"
            changed=$((changed + 1))
            differ=$((differ - 1))
          else
            note "could not move $old, which the list no longer installs"
            stuck="$stuck$old
"
          fi
          ;;
      esac
    done <<< "$dropped"
  fi
  # Kept for the next run: a list held back, or a file that would not move, is tried again.
  [ "$MODE" = install ] && [ "$hold" = 0 ] && printf '%s\n%s' "$current" "$stuck" | grep -v '^$' | sort -u > "$TARGETS"
fi

# Renamed folders, old:new under $HOME. Once every file the list puts in the new folder is there,
# what only the old folder holds (a routine's clones, say) moves across and the old folder goes,
# so a rename leaves no second copy.
RENAMED="systems-judge:owner-corrections"
if [ "$MODE" = install ]; then
  for pair in $RENAMED; do
    old=$HOME/${pair%%:*} new=$HOME/${pair#*:}
    [ -d "$old" ] || continue
    ready=1
    while IFS=$'\t' read -r source target; do
      case $target in "$new"/*) [ -f "$target" ] || ready=0 ;; esac
    done < "$LIST"
    [ "$ready" = 1 ] && [ -d "$new" ] || continue
    for item in "$old"/* "$old"/.[!.]*; do
      [ -e "$item" ] || continue
      [ -e "$new/$(basename "$item")" ] || mv "$item" "$new/" 2>>"$LOG"
    done
    rm -rf "$old" 2>>"$LOG" && note "moved what was left of $old into $new and removed $old"
  done
fi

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
