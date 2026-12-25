#!/bin/bash
# Usage: clean_mac.sh apps | clean [dry] [gone base64]; prints @before/@freed/@moved/@after/@big/@note/@alert
# lines for disk_upkeep.py. Runs over ssh as the login user (full disk access); bash 3.2, as macOS ships.
shopt -s nullglob
export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
H="$HOME"
L="$H/Library"
MODE="${1:-clean}"
DRY=0; [ "${2:-}" = dry ] && DRY=1
GONE="${3:-}"; [ "${2:-}" != dry ] && GONE="${2:-}"
STAMP=$(date +%Y-%m-%d)

kb() { du -sk "$@" 2>/dev/null | awk '{s+=$1} END {printf "%.0f\n", s}'; }
volume() { df -k /System/Volumes/Data 2>/dev/null | awk 'NR==2 {printf "%.0f %.0f\n", $4*1024, $2*1024}'; }

# Deletes what it is given and says how much went. Every path must sit under home.
drop() {
  local what="$1"; shift
  local p n
  for p in "$@"; do
    case "$p" in "$H"/?*) ;; *) echo "@note refused to touch $p"; return ;; esac
  done
  n=$(kb "$@")
  [ "$n" -gt 0 ] || return 0
  [ "$DRY" = 1 ] || rm -rf "$@" 2>/dev/null
  echo "@freed $((n*1024)) $what"
}

# Deletes the files under a folder that have not changed in the given number of days.
drop_old() {
  local what="$1" dir="$2" days="$3" n
  [ -d "$dir" ] || return 0
  case "$dir" in "$H"/?*) ;; *) return ;; esac
  n=$(find "$dir" -type f -mtime +"$days" -print0 2>/dev/null | xargs -0 du -sk 2>/dev/null | awk '{s+=$1} END {printf "%.0f\n", s}')
  [ "$n" -gt 0 ] || return 0
  if [ "$DRY" = 0 ]; then
    find "$dir" -type f -mtime +"$days" -delete 2>/dev/null
    find "$dir" -mindepth 1 -type d -empty -delete 2>/dev/null
  fi
  echo "@freed $((n*1024)) $what"
}

# A cache is cleared once it is bigger than the given number of megabytes.
drop_over() {
  local what="$1" dir="$2" mb="$3"
  [ -d "$dir" ] || return 0
  [ "$(kb "$dir")" -gt $((mb*1024)) ] && drop "$what" "$dir"
}

list_apps() {
  local app id
  for app in /Applications/*.app /Applications/*/*.app "$H"/Applications/*.app; do
    id=$(/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" "$app/Contents/Info.plist" 2>/dev/null)
    [ -n "$id" ] && echo "@app $id|$(basename "$app" .app)"
  done
}

if [ "$MODE" = apps ]; then
  list_apps
  exit 0
fi

read -r free total <<EOF
$(volume)
EOF
echo "@before $free $total"

# Homebrew: old versions of what is installed, its download cache, and libraries nothing needs.
if command -v brew >/dev/null 2>&1; then
  cellar=$(brew --cellar 2>/dev/null); bcache=$(brew --cache 2>/dev/null)
  n=$(kb "$cellar" "$bcache")
  if [ "$DRY" = 0 ]; then
    HOMEBREW_NO_AUTO_UPDATE=1 brew cleanup --prune=14 -s >/dev/null 2>&1
    HOMEBREW_NO_AUTO_UPDATE=1 brew autoremove >/dev/null 2>&1
    m=$(kb "$cellar" "$bcache")
    [ "$n" -gt "$m" ] && echo "@freed $(((n-m)*1024)) Homebrew's old versions and downloads"
  else
    echo "@note Homebrew would drop old versions and downloads"
  fi
fi

# Package managers' download caches, once they grow past a sensible size.
drop_over "npm's download cache" "$H/.npm/_cacache" 1024
drop_old "npm's one-off packages" "$H/.npm/_npx" 30
drop_over "pip's download cache" "$L/Caches/pip" 300
drop_over "Go's build cache" "$L/Caches/go-build" 1024
drop_over "Gradle's cache" "$H/.gradle/caches" 1024
drop_old "Electron downloads" "$L/Caches/electron" 30
drop_old "Electron builder downloads" "$L/Caches/electron-builder" 30
drop_old "node-gyp headers" "$L/Caches/node-gyp" 60
drop_old "nvm downloads" "$H/.nvm/.cache" 30

# Test browsers: only the newest revision of each is ever used.
for root in "$L/Caches/ms-playwright" "$H/.cache/ms-playwright"; do
  [ -d "$root" ] || continue
  for kind in $(ls "$root" 2>/dev/null | sed -n 's/-[0-9][0-9]*$//p' | sort -u); do
    for rev in $(ls "$root" | sed -n "s/^$kind-\([0-9][0-9]*\)$/\1/p" | sort -n | sed '$d'); do
      drop "old test browsers" "$root/$kind-$rev"
    done
  done
done

# Every other app's cache and log files that have sat unused for a month. Apple's own are left to macOS.
for d in "$L"/Caches/*; do
  case "$(basename "$d")" in com.apple.*|CloudKit|Homebrew|pip|go-build|electron|electron-builder|node-gyp|ms-playwright) continue ;; esac
  drop_old "stale app caches" "$d" 30
done
drop_old "old crash reports" "$L/Logs/DiagnosticReports" 14
for d in "$L"/Logs/*; do
  [ "$(basename "$d")" = DiagnosticReports ] && continue
  [ -d "$d" ] && drop_old "old app logs" "$d" 30
done

drop_old "Xcode build products" "$L/Developer/Xcode/DerivedData" 14
drop_old "old iPhone support files" "$L/Developer/Xcode/iOS DeviceSupport" 90
if [ -d /Applications/Xcode.app ] && [ "$DRY" = 0 ]; then
  xcrun simctl delete unavailable >/dev/null 2>&1
fi

# Project build output: the next build remakes it, so it goes once a project has been idle.
idle() { [ -z "$(find "$1" -type f -mtime -"$2" -print -quit 2>/dev/null)" ]; }
if [ -d "$H/Development" ]; then
  while IFS= read -r d; do
    [ -n "$d" ] && idle "$d" 14 && drop "build caches of idle projects" "$d"
  done <<EOF
$(find "$H/Development" -maxdepth 6 \( -name node_modules -o -name .git \) -prune -o -type d \( -name .next -o -name .turbo -o -name .parcel-cache -o -name .nuxt -o -name .svelte-kit \) -prune -print 2>/dev/null)
EOF
  # Installed packages: their own cache after two idle weeks, and all of them once the project has
  # been untouched for two months, because its lockfile puts them back exactly.
  while IFS= read -r nm; do
    [ -n "$nm" ] || continue
    proj=$(dirname "$nm")
    if ls "$proj"/package-lock.json "$proj"/pnpm-lock.yaml "$proj"/yarn.lock "$proj"/bun.lockb >/dev/null 2>&1 && \
       [ -z "$(find "$proj" \( -name node_modules -o -name .git -o -name .next \) -prune -o -type f -mtime -60 -print -quit 2>/dev/null)" ]; then
      drop "packages of projects idle two months" "$nm"
    elif [ -d "$nm/.cache" ] && idle "$nm/.cache" 14; then
      drop "build caches of idle projects" "$nm/.cache"
    fi
  done <<EOF
$(find "$H/Development" -maxdepth 6 -name .git -prune -o -type d -name node_modules -prune -print 2>/dev/null)
EOF
fi

# What an uninstalled app left behind goes to the Trash, where Finder clears it after 30 days.
# Wallets and password managers are only reported: their files can be the only copy of a key.
if [ -n "$GONE" ]; then
  echo "$GONE" | base64 -D 2>/dev/null | while IFS='|' read -r id name; do
    [ -n "$id" ] || continue
    case "$id" in com.apple.*) continue ;; esac
    # Still installed somewhere else, or put back: leave it.
    elsewhere=$(mdfind "kMDItemCFBundleIdentifier == '$id'" 2>/dev/null | grep -v "^$H/.Trash/" | head -1)
    [ -n "$elsewhere" ] && continue
    lower=$(echo "$id $name" | tr '[:upper:]' '[:lower:]')
    case "$lower" in
      *wallet*|*exodus*|*electrum*|*ledger*|*trezor*|*metamask*|*bitcoin*|*monero*|*atomic*|*1password*|*bitwarden*|*keepass*|*lastpass*|*dashlane*)
        echo "@alert $name was uninstalled; its data stays put because it may hold a wallet or passwords"
        continue ;;
    esac
    paths=""
    for p in "$L/Preferences/$id.plist" "$L"/Preferences/ByHost/"$id".*.plist "$L/Caches/$id" \
             "$L/HTTPStorages/$id" "$L/HTTPStorages/$id.binarycookies" "$L/Saved Application State/$id.savedState" \
             "$L/WebKit/$id" "$L/Containers/$id" "$L"/Containers/"$id".* "$L"/Group\ Containers/*."$id" \
             "$L"/Application\ Scripts/"$id"* "$L/Application Support/$id" "$L/Logs/$id"; do
      [ -e "$p" ] && paths="$paths$p
"
    done
    if [ -n "$name" ]; then
      for base in "$L/Application Support" "$L/Caches" "$L/Logs"; do
        for p in "$base"/*; do
          [ "$(basename "$p" | tr '[:upper:]' '[:lower:]')" = "$(echo "$name" | tr '[:upper:]' '[:lower:]')" ] && paths="$paths$p
"
        done
      done
    fi
    for p in "$L"/LaunchAgents/"$id"*.plist; do
      [ "$DRY" = 0 ] && launchctl bootout "gui/$(id -u)" "$p" 2>/dev/null
      paths="$paths$p
"
    done
    [ -n "$paths" ] || continue
    dest="$H/.Trash/Leftovers of $name $STAMP"
    total=0
    while IFS= read -r p; do
      [ -n "$p" ] && [ -e "$p" ] || continue
      n=$(kb "$p"); total=$((total+n))
      if [ "$DRY" = 0 ]; then
        rel=${p#"$L"/}
        mkdir -p "$dest/$(dirname "$rel")" && mv "$p" "$dest/$rel" 2>/dev/null
      fi
    done <<EOF
$paths
EOF
    echo "@moved $((total*1024)) what $name left behind"
  done
fi

# The Trash empties itself only while Finder is set to, so a clean turns the setting back on when
# something has turned it off, and raises it only when it will not stay on.
trash_empties() { [ "$(defaults read com.apple.finder FXRemoveOldTrashItems 2>/dev/null)" = 1 ]; }
if ! trash_empties; then
  [ "$DRY" = 1 ] || defaults write com.apple.finder FXRemoveOldTrashItems -bool true 2>/dev/null
  if trash_empties; then
    echo "@note set the Trash to empty itself after 30 days again"
  else
    echo "@alert The Trash no longer empties itself after 30 days, so what goes there stays until someone empties it"
  fi
fi

read -r free total <<EOF
$(volume)
EOF
echo "@after $free $total"

if [ "$total" -gt 0 ] && { [ $((free*100/total)) -lt 5 ] || { [ "$free" -lt 16106127360 ] && [ $((free*100/total)) -lt 10 ]; }; }; then
  du -xsk "$H"/* "$H"/.[!.]* "$L"/* 2>/dev/null | sort -rn | head -6 | awk '{k=$1; $1=""; sub(/^ /,""); printf "@big %.0f %s\n", k*1024, $0}'
fi
exit 0
