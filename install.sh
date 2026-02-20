#!/usr/bin/env bash
# install.sh — Code Conductor installer
#
# Usage (fresh machine):
#   curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install.sh | bash
#
# Or from an existing clone:
#   bash ~/code-conductor/install.sh

set -euo pipefail

# ── Constants ─────────────────────────────────────────────────────────────────

REPO_URL="https://github.com/Iestin/code-conductor.git"
INSTALL_DIR="$HOME/code-conductor"
VENV="$INSTALL_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
SERVICE="code-conductor-ui"
DEFAULT_MODEL="deepseek-coder:6.7b"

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

add_to_bashrc() {
    # Idempotently append a line to ~/.bashrc
    local line="$1"
    grep -qxF "$line" "$HOME/.bashrc" 2>/dev/null || echo "$line" >> "$HOME/.bashrc"
}

# ── Bootstrap: ensure running from a file, not a pipe ─────────────────────────

bootstrap() {
    # If we're being piped (BASH_SOURCE is empty or not our install.sh), clone
    # the repo and re-exec from the file so the rest of the script can read
    # stdin for interactive prompts.
    local script="${BASH_SOURCE[0]:-}"
    if [[ "$script" != "$INSTALL_DIR/install.sh" ]]; then
        echo
        echo "  ${BOLD}Code Conductor Installer${RESET}"
        echo

        if [[ -d "$INSTALL_DIR/.git" ]]; then
            step "Updating existing clone…"
            git -C "$INSTALL_DIR" pull --quiet
        else
            step "Cloning Code Conductor into $INSTALL_DIR…"
            git clone --quiet "$REPO_URL" "$INSTALL_DIR"
        fi

        exec bash "$INSTALL_DIR/install.sh" "$@" </dev/tty
    fi
}

bootstrap "$@"

# ── Banner ────────────────────────────────────────────────────────────────────

echo
echo "  ${BOLD}Code Conductor Installer${RESET}"
echo "  ${DIM}https://github.com/Iestin/code-conductor${RESET}"
echo

# ── Prompt for scope ──────────────────────────────────────────────────────────

SETUP_WORK=false
printf "  Set up a work account (Bitbucket) in addition to personal (GitHub)? [y/N] "
read -r _ans
[[ "$_ans" =~ ^[Yy] ]] && SETUP_WORK=true

DOCKER_GROUP_CHANGED=false

# ── 1. System packages ────────────────────────────────────────────────────────

header "1 / 10  System packages"

step "Updating apt…"
sudo apt-get update -qq

step "Installing tmux, git, curl, python3…"
sudo apt-get install -y --no-install-recommends \
    tmux git curl ca-certificates \
    python3 python3-venv python3-pip \
    ufw \
    >/dev/null

step "Installing glab (GitLab CLI)…"
if command -v glab &>/dev/null; then
    ok "glab already installed — skipping"
elif apt-cache show glab >/dev/null 2>&1; then
    sudo apt-get install -y --no-install-recommends glab >/dev/null
    ok "glab installed via apt"
else
    _arch=$(dpkg --print-architecture)
    _glab_ver=$(curl -fsSL "https://api.github.com/repos/gitlab-org/cli/releases/latest" \
                | python3 -c "import json,sys; print(json.load(sys.stdin)['tag_name'][1:])")
    curl -fsSL "https://github.com/gitlab-org/cli/releases/download/v${_glab_ver}/glab_${_glab_ver}_linux_${_arch}.tar.gz" \
        -o /tmp/glab.tar.gz
    tar -xzf /tmp/glab.tar.gz -C /tmp
    sudo install -m 755 /tmp/bin/glab /usr/local/bin/glab
    rm -rf /tmp/glab*
    ok "glab ${_glab_ver} installed"
fi

ok "System packages ready"

# ── 2. Node.js ────────────────────────────────────────────────────────────────

header "2 / 10  Node.js 22"

if command -v node &>/dev/null; then
    ok "Node.js $(node --version) already installed — skipping"
else
    step "Installing Node.js 22 via NodeSource…"
    curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - >/dev/null
    sudo apt-get install -y nodejs >/dev/null
    ok "Node.js $(node --version) installed"
fi

# Configure npm global prefix in home dir (avoids sudo for global installs)
mkdir -p "$HOME/.npm-global"
npm config set prefix "$HOME/.npm-global"
add_to_bashrc 'export PATH="$HOME/.npm-global/bin:$PATH"'
export PATH="$HOME/.npm-global/bin:$PATH"

# ── 3. Claude Code ────────────────────────────────────────────────────────────

header "3 / 10  Claude Code"

if command -v claude &>/dev/null; then
    ok "Claude Code already installed — skipping"
else
    step "Installing @anthropic-ai/claude-code…"
    npm install -g @anthropic-ai/claude-code --silent
    ok "Claude Code $(claude --version 2>/dev/null || echo installed)"
fi

# ── 4. Docker ─────────────────────────────────────────────────────────────────

header "4 / 10  Docker"

if command -v docker &>/dev/null; then
    ok "Docker already installed — skipping"
else
    step "Installing Docker via get.docker.com…"
    curl -fsSL https://get.docker.com | sudo sh >/dev/null
    ok "Docker installed"
fi

sudo systemctl enable --now docker >/dev/null 2>&1 || true

if ! groups "$USER" | grep -q docker; then
    step "Adding $USER to the docker group…"
    sudo usermod -aG docker "$USER"
    DOCKER_GROUP_CHANGED=true
    warn "You'll need to log out and back in before Docker works without sudo"
fi

# ── 5. Ollama ─────────────────────────────────────────────────────────────────

header "5 / 10  Ollama"

if command -v ollama &>/dev/null; then
    ok "Ollama already installed — skipping"
else
    step "Installing Ollama…"
    curl -fsSL https://ollama.com/install.sh | sh >/dev/null
    ok "Ollama installed"
fi

# Expose Ollama on all interfaces so Docker containers can reach it
step "Configuring OLLAMA_HOST for Docker access…"
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'EOF'
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama >/dev/null 2>&1 || true

step "Pulling default model ($DEFAULT_MODEL) — this may take a few minutes…"
if ollama list 2>/dev/null | grep -q "$DEFAULT_MODEL"; then
    ok "$DEFAULT_MODEL already present"
else
    ollama pull "$DEFAULT_MODEL"
    ok "$DEFAULT_MODEL ready"
fi

# ── 6. Code Conductor ─────────────────────────────────────────────────────────

header "6 / 10  Code Conductor"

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
add_to_bashrc 'export PATH="$HOME/.local/bin:$PATH"'
export PATH="$BIN_DIR:$PATH"

# orch alias for CLI usage
add_to_bashrc "alias orch=\"$VENV/bin/python $INSTALL_DIR/orchestrator.py\""

# Project directories
mkdir -p "$HOME/projects/personal" "$HOME/projects/work"

ok "Code Conductor installed at $INSTALL_DIR"
info "Web UI: code-conductor"
info "CLI:    orch --source prompt:\"your task\" --project-dir ~/projects/personal/myapp"

# ── 7. Credential directories ─────────────────────────────────────────────────

header "7 / 10  Credential directories"

mkdir -p \
    "$HOME/.claude-personal" \
    "$HOME/.claude-work" \
    "$HOME/.config/gh-personal" \
    "$HOME/.config/gh-work"

# Docker may have created these as root on a previous run — fix ownership
sudo chown -R "$USER:$USER" \
    "$HOME/.claude-personal" \
    "$HOME/.claude-work" \
    2>/dev/null || true

ok "Credential directories ready"

# ── 8. Claude Code Docker image ───────────────────────────────────────────────

header "8 / 10  claude-base Docker image"

if sudo docker image inspect claude-base &>/dev/null; then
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
    sudo docker build -t claude-base "$HOME/docker/claude-base/"
    ok "claude-base image built"
fi

# ── 9. Authentication ─────────────────────────────────────────────────────────

header "9 / 10  Authentication"

# ── Claude — personal ──────────────────────────────────────────────────────────
if [[ -f "$HOME/.claude-personal/.credentials.json" ]]; then
    ok "Claude personal account already authenticated"
else
    echo
    printf "  ${BOLD}Claude Code — personal account${RESET}\n"
    echo
    info "Run the following in a separate terminal, authenticate in your browser,"
    info "then come back here and press Enter:"
    echo
    printf "    ${BOLD}CLAUDE_CONFIG_DIR=$HOME/.claude-personal claude${RESET}\n"
    echo
    pause
    # Copy from default location as a fallback
    if [[ ! -f "$HOME/.claude-personal/.credentials.json" ]] && \
       [[ -f "$HOME/.claude/.credentials.json" ]]; then
        cp "$HOME/.claude/.credentials.json" "$HOME/.claude-personal/"
        ok "Copied credentials from ~/.claude"
    fi
    if [[ -f "$HOME/.claude-personal/.credentials.json" ]]; then
        ok "Claude personal account authenticated"
    else
        warn "Credentials not found at ~/.claude-personal/.credentials.json — you can authenticate later"
    fi
fi

# ── GitHub — personal ─────────────────────────────────────────────────────────
if [[ -f "$HOME/.config/gh-personal/hosts.yml" ]]; then
    ok "GitHub personal account already authenticated"
else
    echo
    printf "  ${BOLD}GitHub — personal account${RESET}\n"
    echo
    info "Launch this container, run 'claude' (authenticate + /quit), then 'gh auth login':"
    echo
    cat <<CMD
    sudo docker run -it --rm \\
        -v $HOME/.claude-personal:/root/.claude \\
        -v $HOME/.config/gh-personal:/root/.config/gh \\
        claude-base bash
CMD
    echo
    info "Inside the container:"
    info "  claude          ← authenticate, then /quit"
    info "  gh auth login   ← choose: GitHub.com, HTTPS, paste a token"
    echo
    pause
    [[ -f "$HOME/.config/gh-personal/hosts.yml" ]] && ok "GitHub personal account authenticated" \
        || warn "~/.config/gh-personal/hosts.yml not found — authenticate later"
fi

# ── Work account (optional) ───────────────────────────────────────────────────
if $SETUP_WORK; then
    echo
    printf "  ${BOLD}Claude Code + Bitbucket — work account${RESET}\n"
    echo
    if [[ -f "$HOME/.claude-work/.credentials.json" ]]; then
        ok "Claude work account already authenticated"
    else
        info "Launch this container and authenticate Claude Code for your work account:"
        echo
        cat <<CMD
    sudo docker run -it --rm \\
        -v $HOME/.claude-work:/root/.claude \\
        -v $HOME/.config/gh-work:/root/.config/gh \\
        claude-base bash
CMD
        echo
        info "Inside the container:"
        info "  claude     ← authenticate, then /quit"
        info ""
        info "For Bitbucket, also run inside the container:"
        info "  echo 'https://USERNAME:APP_PASSWORD@bitbucket.org' > /root/.config/gh/.git-credentials"
        info "  git config --global credential.helper 'store --file /root/.config/gh/.git-credentials'"
        info "  git config --global user.name 'Your Name'"
        info "  git config --global user.email 'you@company.com'"
        echo
        pause
        [[ -f "$HOME/.claude-work/.credentials.json" ]] && ok "Claude work account authenticated" \
            || warn "Authenticate work account later"
    fi
fi

# ── 10. Systemd service + firewall ────────────────────────────────────────────

header "10 / 10  Web UI service & firewall"

# systemd service
if systemctl is-enabled "$SERVICE" &>/dev/null; then
    ok "Service $SERVICE already enabled"
else
    step "Creating systemd service…"
    sudo tee /etc/systemd/system/"$SERVICE".service >/dev/null <<SERVICE
[Unit]
Description=Code Conductor Web UI
After=network.target

[Service]
User=$USER
WorkingDirectory=$INSTALL_DIR/ui
ExecStart=$VENV/bin/python $INSTALL_DIR/ui/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
SERVICE
    sudo systemctl daemon-reload
    sudo systemctl enable --now "$SERVICE"
    ok "Service $SERVICE enabled and started"
fi

# Firewall
step "Opening firewall port 7842 (web UI)…"
sudo ufw allow ssh >/dev/null 2>&1 || true
sudo ufw allow 7842/tcp comment "Code Conductor Web UI" >/dev/null 2>&1 || true
sudo ufw allow from 172.16.0.0/12 to any port 11434 comment "Ollama (Docker)" >/dev/null 2>&1 || true
sudo ufw --force enable >/dev/null 2>&1 || true
ok "Firewall configured"

# ── Summary ───────────────────────────────────────────────────────────────────

LOCAL_IP=$(hostname -I 2>/dev/null | awk '{print $1}' || echo "your-server-ip")

echo
echo "  ${BOLD}${GREEN}✓ Code Conductor installed${RESET}"
echo
printf "  %-20s %s\n" "Web UI" "http://${LOCAL_IP}:7842"
printf "  %-20s %s\n" "Command" "code-conductor"
printf "  %-20s %s\n" "CLI alias" "orch --source prompt:\"task\" --project-dir ~/projects/personal/myapp"
printf "  %-20s %s\n" "Projects" "~/projects/personal/   ~/projects/work/"
echo

if $DOCKER_GROUP_CHANGED; then
    warn "Log out and back in (or run 'newgrp docker') to use Docker without sudo"
    echo
fi

info "To apply PATH changes in your current shell:  source ~/.bashrc"
info "Docs:  https://github.com/Iestin/code-conductor"
echo
