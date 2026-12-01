#!/bin/bash
# hooty-ai install script
# macOS: sets up a venv, installs hooty-ai, and registers a LaunchAgent so it starts on login.
# Linux/Windows: see "Running as a service" in the README.
set -e

if [ "$(uname)" != "Darwin" ]; then
    echo "This installer is for macOS. On Linux, see \"Running as a service\" in the README." >&2
    exit 1
fi

HOOTY_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="$HOOTY_DIR/.venv"
PLIST_NAME="com.hooty.ai"
PLIST_PATH="$HOME/Library/LaunchAgents/${PLIST_NAME}.plist"

echo "=== hooty-ai installer ==="
echo ""

# ── 1. Create venv ──
if [ ! -d "$VENV_DIR" ]; then
    echo "[1/4] Creating Python virtual environment..."
    # Pick the newest Python 3.10+ available (macOS's built-in python3 is too old).
    PYTHON=""
    for candidate in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
            PYTHON="$candidate"
            break
        fi
    done
    if [ -z "$PYTHON" ]; then
        echo "Error: Python 3.10+ is required. Install it with: brew install python" >&2
        exit 1
    fi
    "$PYTHON" -m venv "$VENV_DIR"
else
    echo "[1/4] Virtual environment already exists."
fi

# ── 2. Install dependencies ──
echo "[2/4] Installing dependencies..."
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -e "$HOOTY_DIR"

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
        <string>${VENV_DIR}/bin/hooty-ai</string>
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
        <key>HOOTY_DATA_DIR</key>
        <string>${HOOTY_DIR}/data</string>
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
echo "  Password:   $VENV_DIR/bin/hooty-ai password   (required before using the web UI)"
echo "  Manual run: $VENV_DIR/bin/hooty-ai"
echo "  Settings:   $HOOTY_DIR/data/hooty.yaml (see hooty.example.yaml)"
echo ""
