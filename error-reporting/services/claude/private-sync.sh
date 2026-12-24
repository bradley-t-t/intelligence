#!/usr/bin/env bash
# Keeps the owner's private folder (~/.config/owner/intelligence) the same on every computer; the routines use the Pi's.
# Files edited on a Mac are taken first, with what they replace kept in ~/Archives; a computer that is off waits.
set -uo pipefail

REL=.config/owner/intelligence
HERE=$HOME/$REL
# What the Pi and each Mac last agreed on: one sha256 list per Mac.
SEEN=$HOME/.local/state/private-sync
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15)
OURS="! -name .synced ! -name .taken ! -name .DS_Store ! -path '*/__pycache__/*'"
FAILED=0
[ -d "$HERE" ] || { echo "the private folder is missing on the Pi"; exit 1; }
mkdir -p "$SEEN" || exit 1
# Two passes at once would build the same intelligence.new on a Mac.
exec 9> "$SEEN/lock"
flock -w 600 9 || { echo "another private sync is still running"; exit 1; }
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT

listed() { (cd "$HERE" && eval "find . -type f $OURS -print0" | xargs -0 -r sha256sum); }

# Whether the Pi's copy of a file may hold an edit the Mac never had. With no list yet, only a newer copy counts.
edited_here() {
  local known
  if [ ! -f "$SEEN/$1" ]; then
    [ "$HERE/$2" -nt "$WORK/$1/$2" ]
    return
  fi
  known=$(awk -v n="$2" 'substr($0, 67) == n { sha = $1 } END { print sha }' "$SEEN/$1")
  [ "$(sha256sum < "$HERE/$2" | cut -d' ' -f1)" != "$known" ]
}

# Returns 1 when the computer does not answer and 2 when a file changed on both sides; nothing is sent to it then,
# because a send would replace an edit not yet taken.
take() {
  timeout 60 "${SSH[@]}" "$1" "mkdir -p ~/$REL && cd ~/$REL && touch .taken || exit 1; [ -f .synced ] || exit 0; find . -type f $OURS -newer .synced -print0 | tar --null -T - -cf -" > "$WORK/$1.tar" || return 1
  [ -s "$WORK/$1.tar" ] || return 0
  local names name keep both=""
  names=$(tar -tf "$WORK/$1.tar" | grep -v '/$') || return 0
  mkdir "$WORK/$1" && tar -xf "$WORK/$1.tar" -C "$WORK/$1" || return 1
  while IFS= read -r name; do
    [ -f "$HERE/$name" ] && edited_here "$1" "$name" || continue
    cmp -s "$WORK/$1/$name" "$HERE/$name" || both="$both $name"
  done <<< "$names"
  if [ -n "$both" ]; then
    echo "changed on $1 and on the Pi since they last matched, so neither copy was replaced; make the two the same:$both"
    return 2
  fi
  keep=$HOME/Archives/private-sync/$(date -u +%Y-%m-%dT%H%M%S)-$1
  while IFS= read -r name; do
    [ -f "$HERE/$name" ] && mkdir -p "$keep/$(dirname "$name")" && cp -p "$HERE/$name" "$keep/$name"
  done <<< "$names"
  tar -xf "$WORK/$1.tar" -C "$HERE" || return 1
  echo "took $(wc -l <<< "$names") file(s) from $1"
  # A list is only added to: one started here would name these files alone, and every other would read as edited.
  [ -f "$SEEN/$1" ] || return 0
  while IFS= read -r name; do (cd "$HERE" && sha256sum "$name"); done <<< "$names" >> "$SEEN/$1"
}

pack() { tar -C "$HERE" --exclude=__pycache__ --exclude=.synced --exclude=.taken -cf - .; }

# The new copy is built beside the old one and swapped in, so a cut connection never leaves half a folder.
# Returns 3, with nothing swapped, when a file there changed after it was taken or the check for that failed.
send() {
  listed > "$WORK/$1.sums"
  pack | timeout 60 "${SSH[@]}" "$1" "cd ~/.config/owner && rm -rf intelligence.new && mkdir -m 700 intelligence.new \
    && tar -xf - -C intelligence.new && touch intelligence.new/.synced || exit 1; \
    changed=\$(find intelligence -type f $OURS -newer intelligence/.taken) && [ -z \"\$changed\" ] || { rm -rf intelligence.new; exit 3; }; \
    rm -rf intelligence.old && mv intelligence intelligence.old && mv intelligence.new intelligence && rm -rf intelligence.old" || return
  mv "$WORK/$1.sums" "$SEEN/$1"
}

for host in trenton-mini trenton-mac; do
  take "$host"
  case $? in
    0) ;;
    2) FAILED=1; continue ;;
    *) echo "$host did not answer"; [ "$host" = trenton-mini ] && FAILED=1; continue ;;
  esac
  send "$host"
  case $? in
    0) ;;
    3) echo "a file on $host changed during this pass, so it is taken on the next one" ;;
    *) echo "could not send the private folder to $host"; FAILED=1 ;;
  esac
done
# The brackets end the `if`: without them cmd runs tar only when the folder is missing, and the PC keeps its first copy.
pack | timeout 60 "${SSH[@]}" trentons-desktop \
  '(if not exist .config\owner\intelligence mkdir .config\owner\intelligence) & tar -xf - -C .config/owner/intelligence' \
  || echo "the PC did not answer"
exit $FAILED
