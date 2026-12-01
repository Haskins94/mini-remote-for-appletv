#!/bin/zsh
# Mini Remote for Apple TV — uninstaller
DIR="${0:A:h}"
pkill -f "$DIR/miniremote.py" 2>/dev/null
launchctl bootout "gui/$(id -u)/io.github.miniremote" 2>/dev/null
rm -f "$HOME/Library/LaunchAgents/io.github.miniremote.plist"
rm -rf "$HOME/Applications/Mini Remote.app" "$DIR/venv"
rm -f "$HOME/Library/Logs/MiniRemote.log"
if read -q "?Also delete your pairing keys and settings? [y/N] "; then
  rm -rf "$HOME/Library/Application Support/MiniRemote"
  echo; echo "Settings removed."
fi
echo; echo "Mini Remote uninstalled. You can delete this folder now."
