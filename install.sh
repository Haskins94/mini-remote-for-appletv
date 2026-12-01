#!/bin/zsh
# Mini Remote for Apple TV — installer
# Usage:  ./install.sh            (asks whether to open at login)
#         ./install.sh --login    (also open at login, no questions)
set -e
DIR="${0:A:h}"
APP="$HOME/Applications/Mini Remote.app"
AGENT="$HOME/Library/LaunchAgents/io.github.miniremote.plist"
LOG="$HOME/Library/Logs/MiniRemote.log"

echo "==> Mini Remote for Apple TV"
[[ "$(uname)" == "Darwin" ]] || { echo "This only runs on macOS."; exit 1; }

PY=/usr/bin/python3
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
  echo "Python 3 isn't ready yet. macOS will offer to install the Command Line Tools —"
  echo "click Install, wait for it to finish, then run this installer again."
  xcode-select --install 2>/dev/null || true
  exit 1
fi

echo "==> Setting up Python libraries (this takes a minute)…"
"$PY" -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q -r "$DIR/requirements.txt"

mkdir -p "${LOG:h}"
echo "==> Creating $APP"
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/MacOS/MiniRemote" <<LAUNCHER
#!/bin/zsh
exec "$DIR/venv/bin/python" -W ignore "$DIR/miniremote.py" >> "$LOG" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/MiniRemote"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Mini Remote</string>
  <key>CFBundleIdentifier</key><string>io.github.miniremote</string>
  <key>CFBundleExecutable</key><string>MiniRemote</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>NSLocalNetworkUsageDescription</key><string>Needed to talk to your Apple TV on your home network.</string>
</dict></plist>
PLIST

LOGIN="no"
if [[ "$1" == "--login" ]]; then
  LOGIN="yes"
elif read -q "?==> Open Mini Remote automatically when you log in? [y/N] "; then
  LOGIN="yes"
fi
echo
if [[ "$LOGIN" == "yes" ]]; then
  mkdir -p "${AGENT:h}"
  cat > "$AGENT" <<AGENTPLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>io.github.miniremote</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/open</string><string>-a</string><string>$APP</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict></plist>
AGENTPLIST
  launchctl bootout "gui/$(id -u)/io.github.miniremote" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENT"
  echo "==> Will open at login."
fi

echo "==> Launching. When macOS asks to find devices on your local network, click Allow."
open "$APP"
