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
# Every SSH command starts zsh, which reads this file, so git and gh are signed in there.
SOCK='$HOME/Library/Application Support/supabase-cli-agent/github.sock'
LINE='[[ -n "$SSH_CONNECTION" && -z "$GH_TOKEN" && -S "'$SOCK'" ]] && export GH_TOKEN="$(/usr/bin/nc -U "'$SOCK'" < /dev/null)"'
grep -qF "$LINE" "$HOME/.zshenv" 2>/dev/null || printf '%s\n' "$LINE" >> "$HOME/.zshenv"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "supabase-cli-agent: installed in $APP, ~/bin/mac-supabase points at it"
