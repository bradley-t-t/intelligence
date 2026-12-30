#!/usr/bin/env bash
# Keeps the owner's private folder (~/.config/owner/intelligence) the same on every computer; the routines use the Pi's.
# Files edited on a Mac are taken first, with what they replace kept in ~/Archives for thirty days; a computer that is off waits.
# A JSON file changed on both sides is joined when the edits are to different entries, and held when they meet.
# Exits 1 when a computer was missed, 2 when a file changed on both sides is held, and 3 for both.
set -uo pipefail

REL=.config/owner/intelligence
HERE=$HOME/$REL
# What the Pi and each Mac last agreed on: one sha256 list per Mac.
SEEN=$HOME/.local/state/private-sync
# The JSON files those lists name, each under its sha256: joining two edits needs the copy both started from.
AGREED=$SEEN/agreed
MERGE=$HOME/bin/PrivateSyncMergeService.py
# Compressed, since the MacBook is often on a phone hotspot: the folder packs to an eighth of its size, and sent
# whole at 60 seconds it was cut short there. Each copy gets five minutes, well inside the hourly pass.
SSH=(ssh -C -o BatchMode=yes -o ConnectTimeout=15)
WAIT=300
OURS="! -name .synced ! -name .taken ! -name .DS_Store ! -path '*/__pycache__/*'"
FAILED=0
[ -d "$HERE" ] || { echo "the private folder is missing on the Pi"; exit 1; }
mkdir -p "$SEEN" && mkdir -p -m 700 "$AGREED" || exit 1
# Two passes at once would build the same intelligence.new on a Mac.
exec 9> "$SEEN/lock"
flock -w 600 9 || { echo "another private sync is still running"; exit 1; }
# What this prints can end up on a ticket, so file names, and the errors that may hold them, go here: the last pass only.
exec 2> "$SEEN/private-sync.log"
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT

listed() { (cd "$HERE" && eval "find . -type f $OURS -print0" | xargs -0 -r sha256sum); }

sha() { sha256sum < "$1" | cut -d' ' -f1; }
# The sha256 the Pi and a Mac last agreed on for a file; nothing when there is none.
agreed() { [ ! -f "$SEEN/$1" ] || NAME=$2 awk 'substr($0, 67) == ENVIRON["NAME"] { sha = $1 } END { print sha }' "$SEEN/$1"; }

# Whether the Pi's copy of a file may hold an edit the Mac never had. With no list yet, only a newer copy counts.
edited_here() {
  if [ ! -f "$SEEN/$1" ]; then
    [ "$HERE/$2" -nt "$WORK/$1/$2" ]
    return
  fi
  [ "$(sha "$HERE/$2")" != "$(agreed "$1" "$2")" ]
}

# Keeps each agreed JSON file and drops the ones no list names any more.
keep_agreed() {
  local name sha file
  while IFS= read -r -d '' name; do
    sha=$(sha "$HERE/$name")
    [ -f "$AGREED/$sha" ] || ! grep -qF "$sha  $name" "$SEEN"/trenton-* && continue
    cp "$HERE/$name" "$WORK/agreed" && [ "$(sha "$WORK/agreed")" = "$sha" ] && mv "$WORK/agreed" "$AGREED/$sha"
  done < <(cd "$HERE" && eval "find . -type f -name '*.json' $OURS -print0")
  for file in "$AGREED"/*; do
    [ ! -f "$file" ] || grep -qF "${file##*/}" "$SEEN"/trenton-* || rm -f "$file"
  done
}

# Joins a Mac's edit into the Pi's copy, with both kept in the archive. Fails, changing nothing, when the edits meet.
join() {
  local old here
  [[ $2 == *.json ]] && old=$(agreed "$1" "$2") && [ -n "$old" ] && [ -f "$AGREED/$old" ] || return 1
  here=$(sha "$HERE/$2")
  python3 "$MERGE" "$AGREED/$old" "$WORK/$1/$2" "$HERE/$2" "$WORK/joined" || return 1
  # A file still held by its neighbour is joined again each pass, and one already joined needs no new archive.
  cmp -s "$WORK/joined" "$HERE/$2" && return 0
  mkdir -p "$3/$(dirname "$2")" && cp -p "$HERE/$2" "$3/$2" && cp -p "$WORK/$1/$2" "$3/$2.$1" || return 1
  chmod --reference="$HERE/$2" "$WORK/joined" && cp -p "$WORK/joined" "$HERE/$2.joined" || return 1
  # An edit made here since the read above is not in the joined copy, so it waits for the next pass.
  [ "$(sha "$HERE/$2")" = "$here" ] && mv "$HERE/$2.joined" "$HERE/$2" || { rm -f "$HERE/$2.joined"; return 1; }
}

# What a Mac runs to send its changed files. It goes by change time, since a file moved or copied in keeps an older date
# inside it. A folder moved in whole changes no time on its files, so any changed folder sends every file, and take
# drops the ones that still match. .taken goes last, and only after a full listing: an answer without it is not whole.
# COPYFILE_DISABLE keeps macOS tar from adding a ._ file for each file with extended attributes.
CHANGED="mkdir -p ~/$REL && cd ~/$REL && touch .taken || exit 1
files() { find . -type f $OURS \"\$@\" -print0; }
changed() {
  [ -f .synced ] || return 0
  dirs=\$(find . -mindepth 1 -type d -cnewer .synced) || return 1
  if [ -n \"\$dirs\" ]; then files; else files -cnewer .synced; fi
}
{ changed && printf '.taken\\0'; } | COPYFILE_DISABLE=1 tar --null -T - -cf -"

# Returns 1 when the computer does not answer in full, and 2 when a file changed on both sides, with the other files
# taken; nothing is sent to it then, because a send would replace an edit not yet taken.
take() {
  timeout "$WAIT" "${SSH[@]}" "$1" "$CHANGED" > "$WORK/$1.tar" || return 1
  local name new keep names=() same=() both=() joined=0
  # Under the day's caps-<date> folder, so disk upkeep's expire row clears it at thirty days like every other archive.
  keep=$HOME/Archives/caps-$(date -u +%Y-%m-%d)/private-sync/$(date -u +%Y-%m-%dT%H%M%S)-$1
  mkdir "$WORK/$1" && tar -xf "$WORK/$1.tar" -C "$WORK/$1" && rm "$WORK/$1/.taken" || return 1
  while IFS= read -r -d '' name; do
    new=$(sha "$WORK/$1/$name") && [ -n "$new" ] || return 1
    if [ "$new" = "$(agreed "$1" "$name")" ]; then
      continue
    elif cmp -s "$WORK/$1/$name" "$HERE/$name"; then
      same+=("$name")
    elif [ -f "$HERE/$name" ] && edited_here "$1" "$name"; then
      if join "$1" "$name" "$keep"; then joined=$((joined + 1)); else both+=("$name"); fi
    else
      names+=("$name")
    fi
  done < <(cd "$WORK/$1" && find . -type f -print0)
  if [ ${#names[@]} -gt 0 ]; then
    for name in "${names[@]}"; do
      [ -f "$HERE/$name" ] || continue
      mkdir -p "$keep/$(dirname "$name")" && cp -p "$HERE/$name" "$keep/$name" || return 1
    done
    (cd "$WORK/$1" && printf '%s\0' "${names[@]}" | tar --null -T - -cf -) | tar -xf - -C "$HERE" || return 1
    echo "took ${#names[@]} file(s) from $1"
  fi
  [ "$joined" -eq 0 ] || echo "joined the edits made to $joined file(s) on $1 and on the Pi"
  # A list is only added to: one started here would name these files alone, and every other would read as edited.
  if [ -f "$SEEN/$1" ] && [ $((${#names[@]} + ${#same[@]})) -gt 0 ]; then
    (cd "$WORK/$1" && sha256sum "${names[@]}" "${same[@]}") >> "$SEEN/$1"
  fi
  [ ${#both[@]} -gt 0 ] || return 0
  echo "${#both[@]} file(s) changed on $1 and on the Pi since they last matched, so neither copy was replaced and nothing is sent to $1 until the two are the same; $SEEN/private-sync.log names them"
  printf "changed on $1 and on the Pi: %s\n" "${both[@]}" >&2
  return 2
}

# Packed to a file before a connection opens, so a file that can't be read stops the send instead of going missing.
# .synced goes last, so a copy without it was cut short.
pack() {
  touch "$WORK/.synced" \
    && tar -C "$HERE" --exclude=__pycache__ --exclude=./.synced --exclude=.taken -cf "$WORK/pack.tar" . -C "$WORK" .synced
}

# The new copy is built beside the old one and swapped in, so a cut connection never leaves half a folder.
# Returns 3, with nothing swapped, when a file or folder there changed after it was taken or the check for that failed.
send() {
  listed > "$WORK/$1.sums"
  pack || return 1
  timeout "$WAIT" "${SSH[@]}" "$1" "cd ~/.config/owner && rm -rf intelligence.new && mkdir -m 700 intelligence.new \
    && tar -xf - -C intelligence.new && [ -f intelligence.new/.synced ] && touch intelligence.new/.synced || exit 1; \
    changed=\$(find intelligence -mindepth 1 \( -type d -o -type f $OURS \) -cnewer intelligence/.taken) && [ -z \"\$changed\" ] || { rm -rf intelligence.new; exit 3; }; \
    rm -rf intelligence.old && mv intelligence intelligence.old && mv intelligence.new intelligence && rm -rf intelligence.old" < "$WORK/pack.tar" || return
  mv "$WORK/$1.sums" "$SEEN/$1"
}

for host in trenton-mini trenton-mac; do
  take "$host"
  case $? in
    0) ;;
    2) FAILED=$((FAILED | 2)); continue ;;
    *) echo "$host did not answer"; [ "$host" = trenton-mini ] && FAILED=$((FAILED | 1)); continue ;;
  esac
  send "$host"
  case $? in
    0) ;;
    3) echo "a file on $host changed during this pass, so it is taken on the next one" ;;
    *) echo "could not send the private folder to $host"; FAILED=$((FAILED | 1)) ;;
  esac
done
keep_agreed
# The brackets end the `if`: without them cmd runs tar only when the folder is missing, and the PC keeps its first copy.
pack && timeout "$WAIT" "${SSH[@]}" trentons-desktop \
  '(if not exist .config\owner\intelligence mkdir .config\owner\intelligence) & tar -xf - -C .config/owner/intelligence' \
  < "$WORK/pack.tar" || echo "the PC did not answer"
exit $FAILED
