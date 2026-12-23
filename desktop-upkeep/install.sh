#!/bin/sh
# Installs or updates Desktop Upkeep on this Mac; safe to run again. It belongs on the Mac mini, which is always on and has nobody at it.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
APP="$HOME/.local/share/desktop-upkeep"
LABEL=com.taylorurl.desktop-upkeep
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p "$APP" "$HOME/Library/Logs" "$HOME/Library/LaunchAgents"
cp "$HERE/services/desktop/DesktopUpkeepService.py" "$APP/desktop_upkeep.py"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/opt/homebrew/bin/python3</string><string>$APP/desktop_upkeep.py</string></array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/desktop-upkeep.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/desktop-upkeep.log</string>
</dict>
</plist>
PLIST
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "desktop-upkeep: installed in $APP, running every 5 minutes"
