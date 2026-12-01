#!/usr/bin/env bash
# startup.sh — Enable or disable Code Conductor auto-start on login
#
# Usage:
#   ~/code-conductor/startup.sh

set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$INSTALL_DIR/.venv"

BOLD=$'\033[1m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[0;31m'
DIM=$'\033[2m'
RESET=$'\033[0m'

ok()   { printf "  ${GREEN}✓${RESET} %s\n" "$*"; }
warn() { printf "  ${YELLOW}⚠${RESET}  %s\n" "$*"; }
die()  { printf "\n  ${RED}✗ %s${RESET}\n\n" "$*" >&2; exit 1; }

# ── macOS ──────────────────────────────────────────────────────────────────────

if [[ "$(uname)" == "Darwin" ]]; then
    LABEL="com.code-conductor.ui"
    PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"

    if launchctl list "$LABEL" &>/dev/null; then
        STATUS="enabled"
    else
        STATUS="disabled"
    fi

    echo
    echo "  ${BOLD}Code Conductor auto-start${RESET}  (current: ${STATUS})"
    echo
    printf "  Enable or disable auto-start on login? [enable/disable]: "
    read -r _ans

    case "$_ans" in
        enable)
            mkdir -p "$HOME/Library/LaunchAgents"
            cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
    "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/caffeinate</string>
        <string>-d</string>
        <string>-i</string>
        <string>-s</string>
        <string>${VENV}/bin/python</string>
        <string>-m</string>
        <string>gunicorn</string>
        <string>--bind</string>
        <string>0.0.0.0:7842</string>
        <string>--workers</string>
        <string>1</string>
        <string>--worker-class</string>
        <string>gthread</string>
        <string>--threads</string>
        <string>50</string>
        <string>--timeout</string>
        <string>0</string>
        <string>--keep-alive</string>
        <string>65</string>
        <string>--chdir</string>
        <string>${INSTALL_DIR}/ui</string>
        <string>app:app</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/code-conductor-ui.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/code-conductor-ui.log</string>
</dict>
</plist>
PLIST
            launchctl unload "$PLIST" 2>/dev/null || true
            launchctl load "$PLIST"
            ok "Auto-start enabled — Code Conductor will start on login"
            ;;
        disable)
            if [[ -f "$PLIST" ]]; then
                launchctl unload "$PLIST" 2>/dev/null || true
                rm -f "$PLIST"
            fi
            ok "Auto-start disabled"
            ;;
        *)
            die "Please type 'enable' or 'disable'"
            ;;
    esac

# ── Linux ──────────────────────────────────────────────────────────────────────

elif [[ "$(uname)" == "Linux" ]]; then
    SERVICE="code-conductor-ui"

    if systemctl is-enabled "$SERVICE" &>/dev/null; then
        STATUS="enabled"
    else
        STATUS="disabled"
    fi

    echo
    echo "  ${BOLD}Code Conductor auto-start${RESET}  (current: ${STATUS})"
    echo
    printf "  Enable or disable auto-start on boot? [enable/disable]: "
    read -r _ans

    case "$_ans" in
        enable)
            sudo systemctl enable --now "$SERVICE"
            ok "Auto-start enabled — Code Conductor will start on boot"
            ;;
        disable)
            sudo systemctl disable --now "$SERVICE"
            ok "Auto-start disabled"
            ;;
        *)
            die "Please type 'enable' or 'disable'"
            ;;
    esac

else
    die "Unsupported OS: $(uname)"
fi

echo
