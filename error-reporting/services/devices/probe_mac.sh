#!/bin/bash
# Read-only device guard probe for the Mac. Prints @list (can start code), @fact (compared),
# @info (shown only) and @alert (always wrong) lines. Bash 3.2 as macOS ships it: no mapfile.
shopt -s nullglob
H="$HOME"

item() { printf '@list %s %s\n' "$1" "$2"; }
fact() { printf '@fact %s %s\n' "$1" "$2"; }
info() { printf '@info %s %s\n' "$1" "$2"; }
alert() { printf '@alert %s\n' "$1"; }

# A path no installer puts a program in. The March backdoor was /bin/bash
# running ~/.agent, so the script a shell is handed counts as much as the shell.
hidden_path() {
  case "$1" in
    "$H"/.*|/tmp/*|/private/tmp/*|/var/tmp/*|/private/var/tmp/*|/Users/Shared/*|/private/var/folders/*|/var/folders/*) return 0 ;;
  esac
  return 1
}

# " (<team id>)" for a program inside this account's Library whose signature is whole, else nothing.
# Anything running as this account can write there, so its path says nothing about whose program it is.
library_team() {
  local target team
  case "$1" in "$H"/Library/*) ;; *) return ;; esac
  target="$1"
  case "$target" in *.app/*) target="${target%%.app/*}.app" ;; esac
  codesign --verify --strict -R='anchor apple generic' "$target" 2>/dev/null || return
  team=$(codesign -dv "$target" 2>&1 | sed -n 's/^TeamIdentifier=//p')
  case "$team" in ''|'not set') ;; *) printf ' (%s)' "$team" ;; esac
}

# True when an app's updater is whole and signed by the same team as the app it sits in.
same_team() {
  local app_team tool_team
  codesign --verify --strict -R='anchor apple generic' "$2" 2>/dev/null || return 1
  app_team=$(codesign -dv "$1" 2>&1 | sed -n 's/^TeamIdentifier=//p')
  tool_team=$(codesign -dv "$2" 2>&1 | sed -n 's/^TeamIdentifier=//p')
  [ -n "$app_team" ] && [ "$app_team" != 'not set' ] && [ "$app_team" = "$tool_team" ]
}

# Every launch job on disk, with what it runs.
for f in /Library/LaunchDaemons/*.plist /Library/LaunchAgents/*.plist "$H"/Library/LaunchAgents/*.plist; do
  p0=$(plutil -extract Program raw -o - "$f" 2>/dev/null || plutil -extract ProgramArguments.0 raw -o - "$f" 2>/dev/null)
  p1=$(plutil -extract ProgramArguments.1 raw -o - "$f" 2>/dev/null)
  item launch-jobs "$f -> $p0${p1:+ $p1}$(library_team "$p0")"
  for p in "$p0" "$p1"; do
    [ -n "$p" ] && hidden_path "$p" && alert "A launch job runs from a hidden or temporary path: $f -> $p"
  done
done

# What opens at login, and what launchd is running for this user.
osascript -e 'tell application "System Events" to get name of every login item' 2>/dev/null \
  | tr ',' '\n' | sed 's/^ *//' | while read -r n; do [ -n "$n" ] && item login-items "$n"; done
# Two kinds of job a running program hands launchd, with no plist behind them, are left out: an app
# that is open, and an app's Squirrel updater (ShipIt) that the app started from its own bundle, or that
# is signed by the app's own team once the app that started it has closed. Both end with the session, and
# the apps list below reports the app. Anything else launchd holds is listed.
apps=(/Applications/*.app /Applications/*/*.app "$H"/Applications/*.app)
shipit=Contents/Frameworks/Squirrel.framework/Resources/ShipIt
uid=$(id -u)
tab=$(printf '\t')
nl='
'
launchctl print "gui/$uid" 2>/dev/null \
  | awk '/^\tservices = \{/ {f=1; next} f && /^\t\}/ {f=0} f {print $NF}' \
  | grep -v -E '^(com\.apple\.|application\.com\.apple\.)' \
  | while read -r s; do
      d=$(launchctl print "gui/$uid/$s" 2>/dev/null)
      case "$d" in
        *"$nl${tab}path = (submitted by "*)
          case "$d" in *"$nl${tab}spawn type = app"*) continue ;; esac
          by=$(printf '%s\n' "$d" | sed -n "s/^${tab}path = (submitted by .*\[\([0-9]*\)\])\$/\1/p")
          who=$(ps -o comm= -p "${by:-0}" 2>/dev/null)
          p=$(printf '%s\n' "$d" | sed -n "s/^${tab}program = //p")
          for a in "${apps[@]}"; do
            if [ "$p" = "$a/$shipit" ]; then
              case "$who" in "$a"/*) continue 2 ;; esac
              same_team "$a" "$p" && continue 2
            fi
          done ;;
      esac
      runs=$(printf '%s\n' "$d" | sed -n "s/^${tab}program = //p")
      printf '%s%s\n' "$(printf '%s' "$s" | sed -E 's/(\.[0-9]+)+$//')" "$(library_team "$runs")"
    done \
  | sort -u | while read -r s; do item user-services "$s"; done

# Who can log in, who is an admin, and every key that opens this account.
dscl . list /Users UniqueID 2>/dev/null | awk '$2 >= 500 {print $1}' | while read -r u; do item users "$u"; done
dscl . read /Groups/admin GroupMembership 2>/dev/null | tr ' ' '\n' | tail -n +2 | while read -r u; do item admins "$u"; done
if [ -f "$H/.ssh/authorized_keys" ]; then
  awk '{for (i = 1; i <= NF; i++) if ($i ~ /^(ssh-|ecdsa-|sk-)/) {c = ""; for (j = i + 2; j <= NF; j++) {if (c != "") c = c " "; c = c $j}; print $i " ..." substr($(i+1), length($(i+1)) - 11) " " c; break}}' \
    "$H/.ssh/authorized_keys" | while read -r k; do item authorized-keys "$k"; done
fi
for f in /etc/sudoers.d/*; do item sudoers.d "$(basename "$f")"; done
profiles list 2>/dev/null | grep -o 'profileIdentifier: .*' | while read -r p; do item profiles "$p"; done
grep -v -E '^[[:space:]]*(#|$)|localhost|broadcasthost' /etc/hosts 2>/dev/null | while read -r l; do item hosts "$l"; done

# Every app and who signed it. A new one is new software, signed or not.
for a in "${apps[@]}"; do
  sig=$(codesign -dv "$a" 2>&1)
  team=$(printf '%s\n' "$sig" | sed -n 's/^TeamIdentifier=//p')
  case "$sig" in
    *"not signed at all"*) who=unsigned ;;
    *"Signature=adhoc"*) who=ad-hoc ;;
    *) who=${team:-unknown} ;;
  esac
  # A valid signature with no team id is a certificate of the publisher's own; name it by its leaf hash,
  # which only the holder of its key can sign with, so a reviewed line can pass it and nothing else.
  # Apple's own apps carry no team id either and keep their old name, since their leaf changes with macOS.
  if [ "$who" = 'not set' ] && codesign --verify --strict "$a" 2>/dev/null &&
     ! codesign --verify -R='anchor apple' "$a" 2>/dev/null; then
    d=$(mktemp -d)
    (cd "$d" && codesign -d --extract-certificates "$a" 2>/dev/null)
    [ -s "$d/codesign0" ] && who="leaf $(shasum -a 1 "$d/codesign0" | cut -c1-40 | tr a-f A-F)"
    rm -rf "$d"
  fi
  item apps "${a#/} ($who)"
done

# Chrome extensions, in every profile.
for m in "$H/Library/Application Support/Google/Chrome/"*/Extensions/*/*/manifest.json; do
  ext=$(basename "$(dirname "$(dirname "$m")")")
  prof=$(basename "$(dirname "$(dirname "$(dirname "$(dirname "$m")")")")")
  name=$(plutil -extract name raw -o - "$m" 2>/dev/null)
  item chrome-extensions "$prof: $ext $name"
done | sort -u

# The files the March infection left. Any of them returning means it is back.
for f in "$H/.mainhelper" "$H/.helper" "$H/.agent" "$H/.pass" "$H/.username" /Library/LaunchDaemons/com.finder.helper.plist; do
  [ -e "$f" ] && alert "An Atomic Stealer file is back: $f"
done

# Executables hidden at the top of the home folder, where .agent sat.
find "$H" -maxdepth 1 -type f -name '.*' -perm -100 2>/dev/null | while read -r f; do item hidden-executables "$f"; done

on_off() { if eval "$1" >/dev/null 2>&1; then echo on; else echo off; fi; }
sip=$(on_off "csrutil status | grep -q 'status: enabled'")
gk=$(on_off "spctl --status | grep -q 'assessments enabled'")
fv=$(on_off "fdesetup status | grep -q 'FileVault is On'")
fw=$(on_off "/usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate | grep -q 'enabled'")
xd=$(on_off "[ \"\$(defaults read /Library/Preferences/com.apple.SoftwareUpdate ConfigDataInstall)\" = 1 ]")
cu=$(on_off "[ \"\$(defaults read /Library/Preferences/com.apple.SoftwareUpdate CriticalUpdateInstall)\" = 1 ]")
rl=$(on_off "netstat -an -p tcp | grep -q '\\.22 .*LISTEN'")
fact sip "$sip";              [ "$sip" = on ] || alert "System Integrity Protection is off"
fact gatekeeper "$gk";        [ "$gk" = on ] || alert "Gatekeeper is off"
fact filevault "$fv";         [ "$fv" = on ] || alert "FileVault is off"
fact firewall "$fw";          [ "$fw" = on ] || alert "The firewall is off"
fact xprotect-updates "$xd";  [ "$xd" = on ] || alert "XProtect updates are not installing automatically"
fact security-updates "$cu";  [ "$cu" = on ] || alert "Security updates are not installing automatically"
fact remote-login "$rl"

xp=/Library/Apple/System/Library/CoreServices/XProtect.bundle/Contents/Info.plist
info xprotect "$(defaults read "$xp" CFBundleShortVersionString 2>/dev/null)"
age=$(( ($(date +%s) - $(stat -f %m "$xp" 2>/dev/null || date +%s)) / 86400 ))
[ "$age" -gt 45 ] && alert "XProtect has not updated in $age days"
info macos "$(sw_vers -productVersion)"
exit 0
