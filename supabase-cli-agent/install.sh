#!/bin/sh
# Installs or updates the Supabase CLI agent on this Mac; safe to run again.
# It lives on the Mac mini, which is always on. `ssh trenton-mini ~/bin/mac-supabase <args>` runs the Supabase CLI in the GUI session.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
APP="$HOME/.local/share/supabase-cli-agent"
LABEL=com.taylorurl.supabase-cli-agent
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY=$( [ -x /opt/homebrew/bin/python3 ] && echo /opt/homebrew/bin/python3 || command -v python3 )

mkdir -p "$APP" "$HOME/bin" "$HOME/Library/Logs" "$HOME/Library/LaunchAgents"
cp "$HERE/services/supabase/SupabaseCLIAgentService.py" "$APP/supabase_cli_agent.py"
chmod +x "$APP/supabase_cli_agent.py"
ln -sfn "$APP/supabase_cli_agent.py" "$HOME/bin/mac-supabase"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$APP/supabase_cli_agent.py</string><string>--daemon</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/supabase-cli-agent.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/supabase-cli-agent.log</string>
</dict>
</plist>
PLIST
# Every SSH command starts zsh, which reads ~/.zshenv, so git and gh are signed in there. The login lasts hours, so each
# shell takes a new one, even over one it inherited, and an app opened from SSH gets none to keep until it expires.
cat > "$APP/remote-shell.zsh" <<'REMOTE'
_lent=$(/usr/bin/nc -U "$HOME/Library/Application Support/supabase-cli-agent/github.sock" < /dev/null 2>/dev/null)
[[ -n "$_lent" ]] && export GH_TOKEN="$_lent"
unset _lent
open() { /usr/bin/env -u GH_TOKEN -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY /usr/bin/open "$@" }
REMOTE
touch "$HOME/.zshenv"
KEPT=$(grep -v "supabase-cli-agent/" "$HOME/.zshenv" || true)
LINE='[[ -n "$SSH_CONNECTION" && -r "$HOME/.local/share/supabase-cli-agent/remote-shell.zsh" ]] && source "$HOME/.local/share/supabase-cli-agent/remote-shell.zsh"'
printf '%s\n' ${KEPT:+"$KEPT"} "$LINE" > "$HOME/.zshenv"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "supabase-cli-agent: installed in $APP, ~/bin/mac-supabase points at it"
