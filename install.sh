#!/usr/bin/env bash
# install.sh — Set up and start Cove Chat
#
# Usage:
#   bash ~/cove-chat/install.sh

set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$INSTALL_DIR/.venv"
LABEL="com.cove-chat.ui"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
PORT=7843

BOLD=$'\033[1m'
BLUE=$'\033[0;34m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[0;31m'
DIM=$'\033[2m'
RESET=$'\033[0m'

header() { printf "\n${BOLD}${BLUE}── %s${RESET}\n\n" "$*"; }
step()   { printf "  ${BLUE}▸${RESET} %s\n" "$*"; }
ok()     { printf "  ${GREEN}✓${RESET} %s\n" "$*"; }
warn()   { printf "  ${YELLOW}⚠${RESET}  %s\n" "$*"; }
info()   { printf "  ${DIM}%s${RESET}\n" "$*"; }
die()    { printf "\n  ${RED}✗ %s${RESET}\n\n" "$*" >&2; exit 1; }

echo
echo "  ${BOLD}Cove Chat Installer${RESET}"
echo

[[ "$(uname)" == "Darwin" ]] || die "This installer is for macOS. On Linux, set up gunicorn manually."

# ── 1. Python venv ────────────────────────────────────────────────────────────
header "1 / 3  Python environment"

step "Creating virtual environment…"
python3 -m venv "$VENV"
ok "venv at $VENV"

step "Installing dependencies (flask, gunicorn, trafilatura, httpx)…"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet flask gunicorn ddgs trafilatura httpx
ok "flask + gunicorn + trafilatura + httpx installed"

# ── 2. Ollama check ───────────────────────────────────────────────────────────
header "2 / 3  Ollama check"

if command -v ollama &>/dev/null && curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
    ok "Ollama is running"
elif command -v ollama &>/dev/null; then
    warn "Ollama installed but not running — start it with: ollama serve"
else
    warn "Ollama not found — install from https://ollama.com and run: ollama serve"
fi

# ── 3. LaunchAgent ────────────────────────────────────────────────────────────
header "3 / 3  Auto-start (LaunchAgent)"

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
        <string>${VENV}/bin/python</string>
        <string>-m</string>
        <string>gunicorn</string>
        <string>--bind</string>
        <string>0.0.0.0:${PORT}</string>
        <string>--workers</string>
        <string>1</string>
        <string>--worker-class</string>
        <string>gthread</string>
        <string>--threads</string>
        <string>20</string>
        <string>--timeout</string>
        <string>0</string>
        <string>--keep-alive</string>
        <string>65</string>
        <string>--chdir</string>
        <string>${INSTALL_DIR}/ui</string>
        <string>app:app</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>OLLAMA_BASE</key>
        <string>${OLLAMA_BASE:-http://localhost:11434}</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/cove-chat.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/cove-chat.log</string>
</dict>
</plist>
PLIST

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
ok "LaunchAgent installed and started"

# ── Summary ───────────────────────────────────────────────────────────────────
echo
echo "  ${BOLD}${GREEN}✓ Cove Chat installed${RESET}"
echo
printf "  %-22s %s\n" "Web UI"      "http://localhost:${PORT}"
printf "  %-22s %s\n" "Logs"        "tail -f /tmp/cove-chat.log"
printf "  %-22s %s\n" "Toggle auto-start" "bash ~/cove-chat/startup.sh"
echo
info "Open http://localhost:${PORT} in any browser on this network."
info "To access from other devices, use your Mac's local IP:"
info "  $(ipconfig getifaddr en0 2>/dev/null || echo '<your-mac-ip>'):${PORT}"
echo
