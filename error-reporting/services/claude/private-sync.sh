#!/usr/bin/env bash
# Keeps the owner's private folder (~/.config/owner/intelligence) the same on every computer. The Pi's copy is the
# one the routines use. A file edited on a Mac since the last pass is taken first, then the whole folder is sent out.
# A computer that is off or asleep is left for a later pass. The copy a taken file replaces goes to ~/Archives.
set -uo pipefail

REL=.config/owner/intelligence
HERE=$HOME/$REL
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15)
FAILED=0
[ -d "$HERE" ] || { echo "the private folder is missing on the Pi"; exit 1; }
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT

# Fails when the computer does not answer, and then nothing is sent to it: a send would replace an edit not yet taken.
take() {
  timeout 60 "${SSH[@]}" "$1" "mkdir -p ~/$REL && cd ~/$REL || exit 1; [ -f .synced ] || exit 0; find . -type f ! -name .synced ! -name .DS_Store ! -path '*/__pycache__/*' -newer .synced -print0 | tar --null -T - -cf -" > "$WORK/$1.tar" || return 1
  [ -s "$WORK/$1.tar" ] || return 0
  local names name keep
  names=$(tar -tf "$WORK/$1.tar" | grep -v '/$') || return 0
  keep=$HOME/Archives/private-sync/$(date -u +%Y-%m-%dT%H%M%S)-$1
  while IFS= read -r name; do
    [ -f "$HERE/$name" ] && mkdir -p "$keep/$(dirname "$name")" && cp -p "$HERE/$name" "$keep/$name"
  done <<< "$names"
  tar -xf "$WORK/$1.tar" -C "$HERE" && echo "took $(wc -l <<< "$names") file(s) from $1"
}

pack() { tar -C "$HERE" --exclude=__pycache__ --exclude=.synced -cf - .; }

# The new copy is built beside the old one and swapped in, so a cut connection never leaves half a folder.
send() {
  pack | timeout 60 "${SSH[@]}" "$1" "cd ~/.config/owner && rm -rf intelligence.new && mkdir -m 700 intelligence.new \
    && tar -xf - -C intelligence.new && touch intelligence.new/.synced && rm -rf intelligence.old \
    && mv intelligence intelligence.old && mv intelligence.new intelligence && rm -rf intelligence.old"
}

for host in trenton-mini trenton-mac; do
  if ! take "$host"; then
    echo "$host did not answer"
    [ "$host" = trenton-mini ] && FAILED=1
  elif ! send "$host"; then
    echo "could not send the private folder to $host"
    FAILED=1
  fi
done
# The brackets end the `if`: without them cmd runs tar only when the folder is missing, and the PC keeps its first copy.
pack | timeout 60 "${SSH[@]}" trentons-desktop \
  '(if not exist .config\owner\intelligence mkdir .config\owner\intelligence) & tar -xf - -C .config/owner/intelligence' \
  || echo "the PC did not answer"
exit $FAILED
