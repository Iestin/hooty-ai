#!/bin/bash
# hooty-ai install script
# Sets up venv, installs dependencies, creates LaunchAgent for port 7840
set -e

HOOTY_DIR="$HOME/hooty-ai"
VENV_DIR="$HOOTY_DIR/.venv"
PLIST_NAME="com.hooty.ai"
PLIST_PATH="$HOME/Library/LaunchAgents/${PLIST_NAME}.plist"

echo "=== hooty-ai installer ==="
echo ""

# ── 1. Create venv ──
if [ ! -d "$VENV_DIR" ]; then
    echo "[1/4] Creating Python virtual environment..."
    python3 -m venv "$VENV_DIR"
else
    echo "[1/4] Virtual environment already exists."
fi

# ── 2. Install dependencies ──
echo "[2/4] Installing dependencies..."
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet flask pyyaml duckduckgo-search trafilatura

# ── 3. Create data directory ──
echo "[3/4] Ensuring data directory exists..."
mkdir -p "$HOOTY_DIR/data"

# ── 4. LaunchAgent ──
echo "[4/4] Setting up LaunchAgent..."

# Stop existing service if running
if launchctl list "$PLIST_NAME" &>/dev/null; then
    echo "  Stopping existing service..."
    launchctl bootout "gui/$(id -u)/$PLIST_NAME" 2>/dev/null || true
fi

cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${PLIST_NAME}</string>

    <key>ProgramArguments</key>
    <array>
        <string>${VENV_DIR}/bin/python</string>
        <string>${HOOTY_DIR}/app.py</string>
    </array>

    <key>WorkingDirectory</key>
    <string>${HOOTY_DIR}</string>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>${HOOTY_DIR}/hooty-ai.log</string>

    <key>StandardErrorPath</key>
    <string>${HOOTY_DIR}/hooty-ai.log</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
    </dict>
</dict>
</plist>
PLIST

echo "  Loading LaunchAgent..."
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"

echo ""
echo "=== hooty-ai installed ==="
echo ""
echo "  Dashboard:  http://localhost:7840"
echo "  API:        http://localhost:7840/api/models"
echo "  Log:        $HOOTY_DIR/hooty-ai.log"
echo ""
echo "  Manage:"
echo "    Stop:     launchctl bootout gui/\$(id -u)/$PLIST_NAME"
echo "    Start:    launchctl bootstrap gui/\$(id -u) $PLIST_PATH"
echo "    Log:      tail -f $HOOTY_DIR/hooty-ai.log"
echo ""
echo "  Manual run: cd $HOOTY_DIR && .venv/bin/python app.py"
echo ""
