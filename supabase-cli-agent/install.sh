#!/bin/sh
# Install or update the Supabase CLI agent on this Mac.
#   supabase-cli-agent/install.sh
# Safe to run again. `ssh trenton-mac ~/bin/mac-supabase <args>` then runs the
# Supabase CLI in the GUI session, where its keychain login works.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
APP="$HOME/.local/share/supabase-cli-agent"
LABEL=com.taylorurl.supabase-cli-agent
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY=$( [ -x /opt/homebrew/bin/python3 ] && echo /opt/homebrew/bin/python3 || command -v python3 )

mkdir -p "$APP" "$HOME/bin" "$HOME/Library/Logs" "$HOME/Library/LaunchAgents"
cp "$HERE/supabase_cli_agent.py" "$APP/supabase_cli_agent.py"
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
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "supabase-cli-agent: installed in $APP, ~/bin/mac-supabase points at it"
