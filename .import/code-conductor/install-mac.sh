#!/usr/bin/env bash
# install-mac.sh — Code Conductor installer for macOS
#
# Usage (fresh machine):
#   curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install-mac.sh | bash
#
# Or from an existing clone:
#   bash ~/code-conductor/install-mac.sh

set -euo pipefail

# ── Constants ─────────────────────────────────────────────────────────────────

REPO_URL="https://github.com/Iestin/code-conductor.git"
INSTALL_DIR="$HOME/code-conductor"
VENV="$INSTALL_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
DEFAULT_MODEL="deepseek-coder:6.7b"
LAUNCH_AGENT_LABEL="com.code-conductor.ui"
LAUNCH_AGENT_PLIST="$HOME/Library/LaunchAgents/${LAUNCH_AGENT_LABEL}.plist"

# ── Colours ───────────────────────────────────────────────────────────────────

BOLD=$'\033[1m'
BLUE=$'\033[0;34m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[0;31m'
DIM=$'\033[2m'
RESET=$'\033[0m'

header() { printf "\n${BOLD}${BLUE}── %s %s${RESET}\n" "$*" "$(printf '─%.0s' {1..40})" | cut -c1-60; echo; }
step()   { printf "  ${BLUE}▸${RESET} %s\n" "$*"; }
ok()     { printf "  ${GREEN}✓${RESET} %s\n" "$*"; }
warn()   { printf "  ${YELLOW}⚠${RESET}  %s\n" "$*"; }
info()   { printf "  ${DIM}%s${RESET}\n" "$*"; }
die()    { printf "\n  ${RED}✗ %s${RESET}\n\n" "$*" >&2; exit 1; }

pause() {
    printf "\n  ${YELLOW}▸ Press Enter when done…${RESET} "
    read -r
}

# Idempotently add a line to both ~/.zshrc and ~/.bash_profile
add_to_profile() {
    local line="$1"
    for rc in "$HOME/.zshrc" "$HOME/.bash_profile"; do
        grep -qxF "$line" "$rc" 2>/dev/null || echo "$line" >> "$rc"
    done
}

# ── Bootstrap: ensure running from a file, not a pipe ─────────────────────────
# When piped through curl|bash, BASH_SOURCE[0] is empty.
# We clone/update the repo and re-exec from the file so stdin is available
# for interactive prompts during authentication steps.

bootstrap() {
    local script="${BASH_SOURCE[0]:-}"
    if [[ "$script" != "$INSTALL_DIR/install-mac.sh" ]]; then
        echo
        echo "  ${BOLD}Code Conductor Installer (macOS)${RESET}"
        echo
        if [[ -d "$INSTALL_DIR/.git" ]]; then
            step "Updating existing clone…"
            git -C "$INSTALL_DIR" pull --quiet
        else
            step "Cloning Code Conductor into ${INSTALL_DIR}…"
            git clone --quiet "$REPO_URL" "$INSTALL_DIR"
        fi
        exec bash "$INSTALL_DIR/install-mac.sh" "$@" </dev/tty
    fi
}

bootstrap "$@"

# ── Banner ────────────────────────────────────────────────────────────────────

echo
echo "  ${BOLD}Code Conductor Installer (macOS)${RESET}"
echo "  ${DIM}https://github.com/Iestin/code-conductor${RESET}"
echo

# ── macOS check ───────────────────────────────────────────────────────────────

if [[ "$(uname)" != "Darwin" ]]; then
    die "This script is for macOS only. Use install.sh on Linux."
fi

# ── Prompt for scope ──────────────────────────────────────────────────────────

echo "  Enter the names of the accounts you want to set up (e.g. personal, work, client-acme)."
echo "  Press Enter with no input when done. At least one is required."
echo
ACCOUNTS=()
while true; do
    printf "  Account name (or Enter to finish): "
    read -r _acct
    [[ -z "$_acct" ]] && break
    ACCOUNTS+=("$_acct")
done
[[ ${#ACCOUNTS[@]} -eq 0 ]] && ACCOUNTS=("personal")
echo
ok "Accounts: ${ACCOUNTS[*]}"

SETUP_LAUNCH_AGENT=false
printf "  Auto-start the web UI on login (LaunchAgent)? [y/N] "
read -r _ans2
[[ "$_ans2" =~ ^[Yy] ]] && SETUP_LAUNCH_AGENT=true

# ── 1. Homebrew + CLI tools ───────────────────────────────────────────────────

header "1 / 9  Homebrew + CLI tools"

if ! command -v brew &>/dev/null; then
    die "Homebrew is not installed. Install it first: https://brew.sh"
fi
ok "Homebrew $(brew --version | head -1 | awk '{print $2}')"

step "Installing CLI tools via Homebrew…"
brew install --quiet node tmux git gh glab 2>/dev/null || true
ok "node $(node --version)  tmux $(tmux -V | awk '{print $2}')  gh $(gh --version | head -1 | awk '{print $3}')  glab $(glab --version | awk '{print $3}')"

# ── 2. Claude Code ────────────────────────────────────────────────────────────

header "2 / 9  Claude Code"

# Use ~/.npm-global to avoid needing sudo for global installs
mkdir -p "$HOME/.npm-global"
npm config set prefix "$HOME/.npm-global"
add_to_profile 'export PATH="$HOME/.npm-global/bin:$PATH"'
export PATH="$HOME/.npm-global/bin:$PATH"

if command -v claude &>/dev/null; then
    ok "Claude Code already installed — skipping"
else
    step "Installing @anthropic-ai/claude-code…"
    npm install -g @anthropic-ai/claude-code --silent
    ok "Claude Code $(claude --version 2>/dev/null || echo installed)"
fi

# ── 3. Docker Desktop ─────────────────────────────────────────────────────────

header "3 / 9  Docker Desktop"

if command -v docker &>/dev/null && docker info &>/dev/null 2>&1; then
    ok "Docker is running"
else
    echo
    warn "Docker Desktop is not running (or not installed)."
    info "Download and install it from: https://www.docker.com/products/docker-desktop/"
    info "Open Docker Desktop and wait for it to finish starting up."
    echo
    pause
    if ! docker info &>/dev/null 2>&1; then
        die "Docker is still not available. Install Docker Desktop and rerun this script."
    fi
    ok "Docker is now running"
fi

# ── 4. Ollama ─────────────────────────────────────────────────────────────────

header "4 / 9  Ollama"

if command -v ollama &>/dev/null; then
    ok "Ollama already installed — skipping install"
else
    step "Installing Ollama via Homebrew…"
    brew install --quiet ollama
    ok "Ollama installed"
fi

# Start ollama as a background service if not already running
if ! pgrep -q ollama; then
    step "Starting Ollama service…"
    brew services start ollama 2>/dev/null || ollama serve &>/dev/null &
    sleep 2
fi

if pgrep -q ollama; then
    ok "Ollama is running"
else
    warn "Could not start Ollama automatically. Run 'ollama serve' in a separate terminal."
fi

step "Pulling default model ($DEFAULT_MODEL) — this may take a few minutes…"
if ollama list 2>/dev/null | grep -q "$DEFAULT_MODEL"; then
    ok "$DEFAULT_MODEL already present"
else
    ollama pull "$DEFAULT_MODEL"
    ok "$DEFAULT_MODEL ready"
fi

# ── 5. Code Conductor ─────────────────────────────────────────────────────────

header "5 / 9  Code Conductor"

step "Creating Python virtual environment…"
python3 -m venv "$VENV"

step "Installing Python dependencies (httpx, flask)…"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet httpx flask

# Launcher script
if [[ ! -f "$INSTALL_DIR/code-conductor" ]]; then
    step "Creating launcher script…"
    cat > "$INSTALL_DIR/code-conductor" <<'LAUNCHER'
#!/usr/bin/env bash
exec ~/code-conductor/.venv/bin/python ~/code-conductor/ui/app.py "$@"
LAUNCHER
    chmod +x "$INSTALL_DIR/code-conductor"
fi

# Symlink into ~/.local/bin
mkdir -p "$BIN_DIR"
ln -sf "$INSTALL_DIR/code-conductor" "$BIN_DIR/code-conductor"
add_to_profile 'export PATH="$HOME/.local/bin:$PATH"'
export PATH="$BIN_DIR:$PATH"

# orch alias
add_to_profile "alias orch=\"$VENV/bin/python $INSTALL_DIR/orchestrator.py\""

# Project directories
for _acct in "${ACCOUNTS[@]}"; do
    mkdir -p "$HOME/projects/${_acct}"
done

ok "Code Conductor installed at $INSTALL_DIR"
info "Web UI: code-conductor"
info "CLI:    orch --source prompt:\"your task\" --project-dir ~/projects/personal/myapp"

# ── 6. Credential directories ─────────────────────────────────────────────────

header "6 / 9  Credential directories"

for _acct in "${ACCOUNTS[@]}"; do
    mkdir -p "$HOME/.claude-${_acct}" "$HOME/.config/gh-${_acct}"
done

ok "Credential directories ready: ${ACCOUNTS[*]}"

# ── 7. claude-base Docker image ───────────────────────────────────────────────

header "7 / 9  claude-base Docker image"

if docker image inspect claude-base &>/dev/null; then
    ok "claude-base image already exists — skipping"
else
    step "Writing Dockerfile…"
    mkdir -p "$HOME/docker/claude-base"
    cat > "$HOME/docker/claude-base/Dockerfile" <<'DOCKERFILE'
FROM node:20-bookworm

RUN apt-get update && apt-get install -y \
    git curl wget vim tmux \
    python3 python3-pip \
    build-essential jq gh \
    && rm -rf /var/lib/apt/lists/*

RUN (ARCH=$(dpkg --print-architecture) && \
    GLAB_VER=$(curl -fsSL "https://api.github.com/repos/gitlab-org/cli/releases/latest" \
               | python3 -c "import json,sys; print(json.load(sys.stdin)['tag_name'][1:])") && \
    curl -fsSL "https://github.com/gitlab-org/cli/releases/download/v${GLAB_VER}/glab_${GLAB_VER}_linux_${ARCH}.tar.gz" \
      -o /tmp/glab.tar.gz && \
    tar -xzf /tmp/glab.tar.gz -C /tmp && \
    install -m 755 /tmp/bin/glab /usr/local/bin/glab && \
    rm -rf /tmp/glab*) || echo "glab installation skipped (needed only for GitLab accounts)"

RUN npm install -g @anthropic-ai/claude-code

RUN mkdir /workspace
WORKDIR /workspace

CMD ["bash"]
DOCKERFILE

    step "Building claude-base image (this takes a few minutes)…"
    docker build -t claude-base "$HOME/docker/claude-base/"
    ok "claude-base image built"
fi

# ── 8. Authentication ─────────────────────────────────────────────────────────

header "8 / 9  Authentication"

for _acct in "${ACCOUNTS[@]}"; do
    echo
    printf "  ${BOLD}── Account: ${_acct} ──────────────────────────────────────${RESET}\n"

    # ── Claude Code ───────────────────────────────────────────────────────────
    echo
    if [[ -f "$HOME/.claude-${_acct}/.credentials.json" ]]; then
        ok "Claude (${_acct}) already authenticated"
    else
        info "Run this in a separate terminal, sign in, then /quit:"
        echo
        printf "    ${BOLD}CLAUDE_CONFIG_DIR=$HOME/.claude-${_acct} claude${RESET}\n"
        echo
        pause
        if [[ ! -f "$HOME/.claude-${_acct}/.credentials.json" ]] && \
           [[ -f "$HOME/.claude/.credentials.json" ]]; then
            cp "$HOME/.claude/.credentials.json" "$HOME/.claude-${_acct}/"
            ok "Copied credentials from ~/.claude"
        fi
        [[ -f "$HOME/.claude-${_acct}/.credentials.json" ]] \
            && ok "Claude (${_acct}) authenticated" \
            || warn "Claude (${_acct}) — authenticate later"
    fi

    # ── Source control ────────────────────────────────────────────────────────
    echo
    if [[ -f "$HOME/.config/gh-${_acct}/hosts.yml" ]] || \
       [[ -f "$HOME/.config/gh-${_acct}/config.yml" ]] || \
       [[ -f "$HOME/.config/gh-${_acct}/.git-credentials" ]]; then
        ok "Source control (${_acct}) already authenticated"
    else
        info "Launch this container to authenticate source control for '${_acct}':"
        echo
        cat <<CMD
    docker run -it --rm \\
        -v $HOME/.claude-${_acct}:/root/.claude \\
        -v $HOME/.config/gh-${_acct}:/root/.config/gh \\
        claude-base bash
CMD
        echo
        info "Inside the container, authenticate Claude then your source control platform:"
        info "  claude                ← sign in, then /quit"
        info ""
        info "  GitHub:    gh auth login"
        info "  GitLab:    glab auth login"
        info "  Bitbucket: echo 'https://USER:APP_PASSWORD@bitbucket.org' \\"
        info "               > /root/.config/gh/.git-credentials"
        echo
        pause
        if [[ -f "$HOME/.config/gh-${_acct}/hosts.yml" ]]; then
            ok "GitHub (${_acct}) authenticated"
        elif [[ -f "$HOME/.config/gh-${_acct}/config.yml" ]]; then
            ok "GitLab (${_acct}) authenticated"
        elif [[ -f "$HOME/.config/gh-${_acct}/.git-credentials" ]]; then
            ok "Bitbucket (${_acct}) authenticated"
        else
            warn "Source control (${_acct}) — authenticate later"
        fi
    fi
done

# ── 9. LaunchAgent (auto-start on login) ──────────────────────────────────────

header "9 / 9  Web UI auto-start"

if $SETUP_LAUNCH_AGENT; then
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$LAUNCH_AGENT_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
    "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LAUNCH_AGENT_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${VENV}/bin/python</string>
        <string>${INSTALL_DIR}/ui/app.py</string>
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
    <string>/tmp/code-conductor-ui.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/code-conductor-ui.log</string>
</dict>
</plist>
PLIST

    launchctl unload "$LAUNCH_AGENT_PLIST" 2>/dev/null || true
    launchctl load "$LAUNCH_AGENT_PLIST"
    ok "LaunchAgent installed — web UI will start on login"
    info "Logs: /tmp/code-conductor-ui.log"
    info "Stop:  launchctl unload $LAUNCH_AGENT_PLIST"
else
    ok "Skipped — start the web UI manually:"
    info "  code-conductor"
    info "  (or: tmux new -s cc  →  code-conductor)"
fi

# ── Summary ───────────────────────────────────────────────────────────────────

echo
echo "  ${BOLD}${GREEN}✓ Code Conductor installed${RESET}"
echo
printf "  %-22s %s\n" "Web UI" "http://localhost:7842"
printf "  %-22s %s\n" "Command" "code-conductor"
printf "  %-22s %s\n" "CLI alias" "orch --source prompt:\"task\" --project-dir ~/projects/${ACCOUNTS[0]}/myapp"
printf "  %-22s %s\n" "Projects" "$(for _a in "${ACCOUNTS[@]}"; do printf "~/projects/%s/  " "$_a"; done)"
echo

if ! $SETUP_LAUNCH_AGENT; then
    info "To start the web UI now:  code-conductor"
fi
info "To apply PATH changes in your current shell:  source ~/.zshrc"
info "Docs:  https://github.com/Iestin/code-conductor"
echo
