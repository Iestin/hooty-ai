# AI Dev Server — Claude Code + Local LLM Orchestration

An AI-powered development server where Claude Code acts as the senior architect — planning projects, delegating implementation tasks to local LLM agents, reviewing their output, and submitting polished PRs for your approval. Starts as a proof of concept on a Raspberry Pi 5, with a clear upgrade path to a Mac Mini for faster local inference.

---

## Table of Contents

1. [Architecture Overview](#1-architecture-overview)
2. [Hardware — Phase 1 (Pi 5 Proof of Concept)](#2-hardware--phase-1-pi-5-proof-of-concept)
3. [Hardware — Phase 2 (Mac Mini Upgrade)](#3-hardware--phase-2-mac-mini-upgrade)
4. [Pi 5 — OS & Initial Setup](#4-pi-5--os--initial-setup)
5. [Boot from NVMe SSD](#5-boot-from-nvme-ssd)
6. [Secure the Server](#6-secure-the-server)
7. [Install Docker](#7-install-docker)
8. [Install Ollama (Local LLM)](#8-install-ollama-local-llm)
9. [Set Up Claude Code Docker Images](#9-set-up-claude-code-docker-images)
10. [Install the Orchestrator](#10-install-the-orchestrator)
11. [The Orchestration Workflow](#11-the-orchestration-workflow)
12. [Orchestrator Web UI](#12-orchestrator-web-ui)
13. [Project Configuration & CLAUDE.md](#13-project-configuration--claudemd)
14. [Running Projects in Containers](#14-running-projects-in-containers)
15. [VS Code & Cursor Remote Access](#15-vs-code--cursor-remote-access)
16. [Install code-server (Browser Access)](#16-install-code-server-browser-access)
17. [Install Tailscale (Remote Access)](#17-install-tailscale-remote-access)
18. [Multi-Repo Project Setup](#18-multi-repo-project-setup)
19. [Upgrading to Mac Mini](#19-upgrading-to-mac-mini)
20. [Maintenance & Backups](#20-maintenance--backups)
21. [Troubleshooting](#21-troubleshooting)

---

## 1. Architecture Overview

### The Concept

```
You (any device, any browser)
    │
    ▼
code-server / SSH (on Pi or Mac Mini)
    │
    ▼
orchestrator.py  ← the pipeline controller (runs on host)
    │
    ├── 1. Resolves task (GitHub issue / .md file / CLI prompt)
    ├── 2. Calls Claude Code → structured plan with non-overlapping subtasks
    ├── 3. Creates a git feature branch
    ├── 4. Runs local LLM agents in parallel (one per subtask)
    ├── 5. Calls Claude Code → reviews diffs, fixes issues, implements complex tasks
    └── 6. Calls Claude Code → commits, pushes, creates PR
```

### Why This Works

- **orchestrator.py** is the brain of the pipeline — it controls the workflow, drives Claude and Ollama as subordinate workers, and manages the git operations. It never improvises; Claude and the local LLMs only do what the script asks.
- **Claude Code** is the senior engineer — it plans, partitions work, reviews agent output, and makes final decisions. Its CLI subprocess interface means you use your existing subscription, not per-token API billing.
- **Local LLM** is the workhorse — it generates boilerplate, first drafts, tests, and documentation in parallel. It runs unlimited and free, burning through the easy 80% without touching your Claude limits.
- **You** review the final PR. The AI does the implementation loop; you stay in the decision-making seat.

### What Runs Where

| Component | Runs On | Purpose |
|---|---|---|
| orchestrator.py | Pi 5 / Mac Mini (host) | Pipeline controller |
| Ollama (local LLM) | Pi 5 / Mac Mini (host) | Parallel agent draft generation |
| Claude Code | Pi 5 / Mac Mini (CLI), Anthropic cloud (inference) | Planning, review, refinement, commits |
| Docker | Pi 5 / Mac Mini | Project isolation, running/testing project code |
| code-server | Pi 5 / Mac Mini | Browser-based access from any device |
| VS Code / Cursor | Your laptop | Full editor via Remote-SSH extension |
| Tailscale | All devices | Secure remote access |
| Git | Project directories | Version control, PRs |

### A Note on Host Execution

The orchestrator runs Claude Code directly on the host filesystem, not inside a Docker container. This is a deliberate tradeoff — it simplifies account switching and avoids container overhead for the orchestration layer. Since the Pi is a dedicated server (not your personal machine), the risk is contained. However, be aware that Claude Code with `--dangerously-skip-permissions` during the review phase has access to the full host filesystem from the project directory. If this concerns you, the manual container workflow (Section 13) provides full Docker isolation as an alternative.

---

## 2. Hardware — Phase 1 (Pi 5 Proof of Concept)

This phase proves the concept. Local LLM inference will be slow (~2-5 tokens/sec for 7B models) but functional. The orchestration workflow, Docker isolation, and remote access all work identically to the final setup.

### Shopping List

- Raspberry Pi 5 — **16GB RAM**
- Raspberry Pi M.2 HAT+
- NVMe SSD — 2TB (2230 or 2242 form factor — check HAT compatibility)
- Case with cooling (heatsink case or official active cooler)
- Official Raspberry Pi 27W USB-C power supply
- MicroSD card (32GB, for initial setup only)

### Approximate Cost: **$260–310**

**WiFi is fine.** All traffic is lightweight — text to/from Anthropic's servers and local LLM inference. No Ethernet required, but use 5GHz if your signal is strong enough.

---

## 3. Hardware — Phase 2 (Mac Mini Upgrade)

Once you've validated the workflow on the Pi, the Mac Mini dramatically improves local LLM speed and opens up larger models.

### Recommended Configuration

| Config | RAM | Local Model Capability | Price |
|---|---|---|---|
| Mac Mini M4 (base) | 16GB | Up to ~13B comfortably | ~$500 |
| **Mac Mini M4 (upgraded)** | **24GB** | **Up to ~20-30B, sweet spot** | **~$700** |

The 24GB model is strongly recommended. The extra $200 buys significantly better local model performance thanks to Apple Silicon's unified memory architecture.

### Speed Comparison

| Model Size | Pi 5 (CPU) | Mac Mini M4 16GB | Mac Mini M4 24GB |
|---|---|---|---|
| 7B | ~2-5 tok/s | ~30-50 tok/s | ~30-50 tok/s |
| 13B | ~1-2 tok/s | ~12-20 tok/s | ~12-20 tok/s |
| 16B-20B | Painful | Tight on RAM | ~10-20 tok/s |

### Migration Path

Everything you set up on the Pi transfers directly to the Mac Mini:
- Docker containers and images → export/import
- Project files → rsync or copy the NVMe
- Ollama models → re-pull (one command each)
- CLAUDE.md and project configs → in your git repos already
- code-server, Tailscale → same install process

You can also keep the Pi running alongside the Mac Mini as a secondary node or repurpose it for Home Assistant, network monitoring, etc.

---

## 4. Pi 5 — OS & Initial Setup

### Flash the OS

1. Download [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on another computer.
2. Insert your microSD card.
3. In Imager, choose:
   - **Device:** Raspberry Pi 5
   - **OS:** Raspberry Pi OS Lite (64-bit) — no desktop environment needed
   - **Storage:** your microSD card
4. Click "Edit Settings" before writing:
   - **Hostname:** `ai-server` (or your preference)
   - **Enable SSH:** Yes, with public-key authentication only
   - **Username/Password:** set a strong password
   - **WiFi:** your SSID and password (use 5GHz network if available)
   - **Locale:** your timezone and keyboard layout
5. Write the image.

### Generate an SSH Key (If You Don't Have One)

On your current computer:

```bash
ssh-keygen -t ed25519 -C "laptop-your-ai-server-name-access" -f ~/.ssh/your-ai-server-name
```

The `-C` flag is just a comment — a human-readable label embedded in the public key to help you identify it later. It has no effect on authentication. The convention used here is `[computer]-your-ai-server-name-access`, so you can tell at a glance which machine a key belongs to when reading `authorized_keys`.

The `-f` flag sets the filename. This creates `~/.ssh/your-ai-server-name` (private key) and `~/.ssh/your-ai-server-name.pub` (public key), rather than the generic default `id_ed25519`. Naming keys per-server keeps `~/.ssh/` tidy if you connect to multiple servers.

### Where Your Keys Are Stored

The `~/.ssh/` shorthand works in terminals on all platforms, but means different things depending on your OS:

| OS | Full path |
|---|---|
| Mac | `/Users/YourName/.ssh/` |
| Linux | `/home/yourname/.ssh/` |
| Windows | `C:\Users\YourName\.ssh\` |

**On Windows**, `~` only works in PowerShell, Git Bash, or WSL — not in File Explorer or Command Prompt. To browse to your keys in File Explorer, type this in the address bar:

```
%USERPROFILE%\.ssh\
```

Note: `.ssh` is a hidden folder. If you can't see it, enable **View → Show → Hidden items** in File Explorer.

**The `ssh-keygen` command** requires PowerShell (Windows 10+), Git Bash, or WSL on Windows. It won't work in the old Command Prompt.

To make SSH use it automatically, add an entry to `~/.ssh/config`:

```
Host ai-server
    HostName ai-server.local
    User your-username
    IdentityFile ~/.ssh/your-ai-server-name
```

> **⚠️ Common mistake:** Once the config entry is set up, connect using the alias (`ssh ai-server`) — typing `ssh your-username@ai-server.local` bypasses the config entirely and SSH won't find your named key.

Then you can connect with just `ssh ai-server` instead of the full command.

**This config entry is required when using a custom key name.** SSH only tries a handful of default filenames (`id_ed25519`, `id_rsa`, etc.) automatically. If you named your key with `-f`, SSH won't find it on its own and you'll get `Permission denied (publickey)`. You have two options:

- **Specify the key inline** (quick fix):
  ```bash
  ssh -i ~/.ssh/your-ai-server-name your-username@ai-server.local
  ```

- **Add the `~/.ssh/config` entry** (permanent fix — do this once and forget it):
  ```bash
  ssh ai-server
  ```

The config entry is the better long-term solution.

Your public key is at `~/.ssh/your-ai-server-name.pub`. Paste this into Imager's SSH config.

> **Connecting from multiple computers?** Each computer needs its own key pair — never copy a private key between machines. See Section 6 for how to add more computers after initial setup.

### First Boot

**On the Pi:**

1. Insert the microSD into the Pi 5 and power it on.
2. Wait 30–60 seconds for it to fully boot. You don't need a monitor or keyboard — this is headless from here on.

**Back on your laptop:**

3. Verify the Pi is reachable:

```bash
ping ai-server.local
```

4. SSH in:

```bash
ssh ai-server
```

If you haven't added the `~/.ssh/config` entry yet, specify the key manually:

```bash
ssh -i ~/.ssh/your-ai-server-name your-username@ai-server.local
```

> **All remaining steps in this guide are run over SSH from your laptop**, unless explicitly noted otherwise. You should not need a monitor or keyboard attached to the Pi again.

5. Update everything:

```bash
sudo apt update && sudo apt full-upgrade -y
sudo reboot
```

6. SSH back in after the reboot (wait ~30 seconds):

```bash
ssh ai-server
```

### WiFi Notes

- **Assign a static IP** via DHCP reservation on your router so the address doesn't change.
- **5GHz is preferred** over 2.4GHz for lower latency.
- **Always use tmux** inside containers — sessions survive WiFi drops.
- If WiFi is unreliable in the room, consider a powerline Ethernet adapter (~$30-50).

---

## 5. Boot from NVMe SSD

### Install the M.2 HAT+

1. Power off the Pi.
2. Attach the M.2 HAT+ per the [official instructions](https://www.raspberrypi.com/documentation/accessories/m2-hat-plus.html).
3. Insert your NVMe SSD.
4. Reassemble and power on.

### Clone the OS to NVMe

Verify the drive is detected (should show `nvme0n1`):

```bash
lsblk
```

Install rpi-clone (not in default apt repos):

```bash
sudo wget https://raw.githubusercontent.com/billw2/rpi-clone/master/rpi-clone \
    -O /usr/local/sbin/rpi-clone
sudo chmod +x /usr/local/sbin/rpi-clone
```

Clone the SD card to NVMe:

```bash
sudo rpi-clone nvme0n1
```

### Set NVMe as Boot Device

```bash
sudo raspi-config
# Advanced Options → Boot Order → NVMe/USB Boot
sudo reboot
```

Verify:

```bash
lsblk
# Root (/) should be on nvme0n1p2
```

**If booting from NVMe succeeded, you can now remove the microSD card:**

1. Power off the Pi: `sudo poweroff`
2. Remove the microSD card
3. Power back on — it should boot from NVMe

If the Pi fails to boot after removing the microSD, reinsert it and check the boot order configuration.

### Expand Filesystem

```bash
sudo raspi-config
```

Choose **Advanced Options → Expand Filesystem**, then reboot:

```bash
sudo reboot
```

After rebooting, verify the full capacity is available:

```bash
df -h
```

---

## 6. Secure the Server

### SSH Hardening

```bash
sudo nano /etc/ssh/sshd_config
```

This file already contains these settings — they're just commented out or set to insecure defaults. **Do not add new lines at the bottom.** Instead, use `Ctrl+W` to search for each setting, then uncomment the line (remove the `#`) and change the value:

| Search for | Change to |
|---|---|
| `#PasswordAuthentication yes` | `PasswordAuthentication no` |
| `#PermitRootLogin prohibit-password` | `PermitRootLogin no` |
| `#MaxAuthTries 6` | `MaxAuthTries 3` |

If a line is missing entirely, add it at the bottom of the file.

Save with `Ctrl+O`, exit with `Ctrl+X`, then restart SSH:

```bash
sudo systemctl restart ssh
```

**⚠️ Before closing your current session, open a new terminal and confirm you can still SSH in. If you've misconfigured something you could lock yourself out — your existing session will stay open and let you fix it.**

### Adding SSH Keys from Additional Computers

Each computer that connects to the server needs its own SSH key pair. **Never copy a private key from one machine to another** — if that machine is ever lost or compromised, you can't revoke just its access. Each computer gets its own key; you revoke access by deleting that key's line from `authorized_keys`.

**On the new computer**, generate a key and print the public key:

```bash
ssh-keygen -t ed25519 -C "desktop-your-ai-server-name-access" -f ~/.ssh/your-ai-server-name
cat ~/.ssh/your-ai-server-name.pub
```

**On the server** (via an existing SSH session from a computer that already has access), append the new key:

```bash
echo "paste-the-new-computers-public-key-here" >> ~/.ssh/authorized_keys
```

The new computer can now SSH in immediately — no restart required.

Verify what's in `authorized_keys` — each line is one computer:

```bash
cat ~/.ssh/authorized_keys
# ssh-ed25519 AAAA...abc laptop-your-ai-server-name-access
# ssh-ed25519 AAAA...def desktop-your-ai-server-name-access
# ssh-ed25519 AAAA...ghi work-laptop-your-ai-server-name-access
```

To revoke a computer's access, delete its line from the file.

### Firewall

UFW (Uncomplicated Firewall) is a frontend for Linux's built-in firewall. It lets you define which network traffic is allowed in and out of the server.

```bash
sudo apt install ufw -y
```
Installs UFW. It's not always pre-installed on Raspberry Pi OS Lite.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
```
Sets the baseline policy: block all incoming connections by default, allow all outgoing. This means nothing can reach the server unless you explicitly open a port below.

```bash
sudo ufw allow ssh
```
Opens port 22 (SSH). **Do this before enabling the firewall** — if you forget, you'll lock yourself out of the server.

```bash
sudo ufw allow 8080    # code-server
sudo ufw allow 9443    # Portainer (optional)
```
Opens the ports for code-server (browser IDE) and Portainer (container management UI). Skip the Portainer line if you're not installing it.

```bash
sudo ufw allow from 172.16.0.0/12 to any port 11434
```
Opens Ollama's port (11434) but only for traffic coming from Docker's private network range — not your whole LAN. This lets Docker containers talk to Ollama without exposing it to every device on your network. See the note below for more detail.

```bash
sudo ufw enable
```
Activates the firewall with the rules you've defined. You'll be asked to confirm since it could disrupt existing connections.

```bash
sudo ufw status
```
Shows all active rules so you can verify everything looks right.

**Note on Ollama exposure:** `OLLAMA_HOST=0.0.0.0` (set in Section 8) makes Ollama listen on all interfaces so Docker containers can reach it. The firewall rule above limits access to Docker's private network range (`172.16.0.0/12`, which covers all standard Docker bridge networks including user-defined networks) rather than your entire local network. If you need to access Ollama from other LAN devices, change the rule to `sudo ufw allow 11434`, but be aware that exposes your local LLM to anything on the network.

**Note on orchestrator access:** The orchestrator runs on the host and accesses Ollama via `localhost`, which bypasses UFW entirely (UFW only filters external traffic). No additional firewall rule is needed for the orchestrator.

### Automatic Security Updates

```bash
sudo apt install unattended-upgrades -y
sudo dpkg-reconfigure -plow unattended-upgrades
```

---

## 7. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
exit
```

SSH back in, verify:

```bash
docker --version
docker run hello-world
docker compose version
```

---

## 8. Install Ollama (Local LLM)

### Install Ollama

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

### Pull a Coding Model

For the Pi 5 (7B-8B models only for reasonable speed):

Primary recommendation — strong code model (will be slow on Pi 5; use the smaller option if it's too painful):

```bash
ollama pull deepseek-coder-v2:16b-lite-instruct-q4_0
```

Smaller/faster alternative:

```bash
ollama pull deepseek-coder:6.7b
```

Good general alternative:

```bash
ollama pull codellama:7b
```

### Verify It Works

```bash
ollama run deepseek-coder:6.7b "Write a Python function that reverses a linked list"
```

This will be slow on the Pi (~2-5 tokens/sec). That's expected. The orchestration workflow runs this in the background while Claude Code handles other tasks.

### Ollama Runs as a Service

Ollama automatically starts on boot and exposes an API at `http://localhost:11434`. Claude Code will interact with it via this API. Verify:

```bash
curl http://localhost:11434/api/tags
```

### Configure Ollama for Container Access

Docker containers need to reach Ollama on the host. Set Ollama to listen on all interfaces by creating a systemd override manually:

```bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo nano /etc/systemd/system/ollama.service.d/override.conf
```

> **Note:** The guide uses `sudo nano` directly instead of `sudo systemctl edit ollama` — the latter can fail with a misleading error about empty contents even when no override file exists yet.

Add:

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
```

Save with `Ctrl+O`, exit with `Ctrl+X`, then reload and restart:

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

Verify it took:

```bash
sudo systemctl show ollama --property=Environment --no-pager
# Should include: OLLAMA_HOST=0.0.0.0
# (it appears at the end of the PATH line — use --no-pager to avoid truncation)
```

Containers can now reach Ollama at `http://host.docker.internal:11434` or the host's IP.

---

## 9. Set Up Claude Code Docker Images

### Create the Base Dockerfile

```bash
mkdir -p ~/docker/claude-base
nano ~/docker/claude-base/Dockerfile
```

```dockerfile
FROM node:20-bookworm

# Install development tools
RUN apt-get update && apt-get install -y \
    git \
    curl \
    wget \
    vim \
    tmux \
    python3 \
    python3-pip \
    build-essential \
    jq \
    gh \
    && rm -rf /var/lib/apt/lists/*

# Install Claude Code globally
RUN npm install -g @anthropic-ai/claude-code

# Create workspace
RUN mkdir /workspace
WORKDIR /workspace

CMD ["bash"]
```

**Note:** `gh` (GitHub CLI) is included for creating PRs from within containers. You'll authenticate it during setup.

Build:

```bash
cd ~/docker/claude-base
docker build -t claude-base .
```

### Authenticate Claude Code and GitHub

Rather than baking auth tokens into Docker images with `docker commit` (which risks exposing tokens if an image is ever pushed to a registry), store credentials on the host and mount them into containers at runtime.

### Account-Specific Credential Directories

Create the credential directories and authenticate each account by running a temporary container. The container starts an interactive session where you complete the login flows, and the resulting tokens are saved to the host directories.

```bash
mkdir -p ~/.claude-personal ~/.config/gh-personal
mkdir -p ~/.claude-work ~/.config/gh-work   # gh-work stores git credentials for Bitbucket, not gh CLI config
```

#### Create a GitHub Personal Access Token (Classic)

Before authenticating, create a token at [github.com/settings/tokens](https://github.com/settings/tokens):

1. Click **Generate new token → Generate new token (classic)**
2. Give it a descriptive name (e.g. `my-ai-server`)
3. Set an expiration (90 days is a reasonable balance)
4. Select these scopes:
   - `repo` — full repository access
   - `read:org` — read org membership and teams
   - `workflow` — update GitHub Actions workflows
5. Click **Generate token** and copy it immediately — it won't be shown again

#### Create a Bitbucket App Password

Before authenticating the work account, create a Bitbucket App Password at [bitbucket.org/account/settings/app-passwords](https://bitbucket.org/account/settings/app-passwords):

1. Click **Create app password**
2. Give it a descriptive label (e.g. `my-ai-server`)
3. Select these permissions:
   - **Repositories:** Read, Write
   - **Pull requests:** Read, Write
   - **Account:** Read
4. Click **Create** and copy the password immediately — it won't be shown again

#### Authenticate Personal Account (GitHub)

```bash
docker run -it --rm \
    -v ~/.claude-personal:/root/.claude \
    -v ~/.config/gh-personal:/root/.config/gh \
    claude-base bash
```

Inside the container, run each step separately:

**1. Authenticate Claude Code:**

```bash
claude
```

This launches Claude Code and triggers the auth flow:
- It prints a URL and a one-time code
- Open the URL in a browser on your laptop, enter the code, and sign in with your Anthropic account
- Once authenticated, exit Claude Code with `/quit` or press `Ctrl+C` — you need to be back at the shell prompt before continuing

**2. Authenticate GitHub CLI:**

```bash
gh auth login
```

- Choose `GitHub.com`
- Choose `HTTPS` as the preferred protocol
- Choose `Paste an authentication token`
- Paste your personal access token
- The token is saved to `~/.config/gh-personal` on the host

```bash
exit
```

#### Authenticate Work Account (Bitbucket)

The `gh` CLI is GitHub-specific and doesn't support Bitbucket. For work repos, git credentials are stored in `~/.config/gh-work/` — the same directory that gets mounted into containers as `/root/.config/gh`, so the existing mount structure works without changes.

```bash
docker run -it --rm \
    -v ~/.claude-work:/root/.claude \
    -v ~/.config/gh-work:/root/.config/gh \
    claude-base bash
```

Inside the container, authenticate Claude Code and set up git for Bitbucket:

```bash
# Authenticate Claude Code
claude
```

This launches Claude Code and triggers the auth flow. Once authenticated, exit with `/quit` or `Ctrl+C` to return to the shell prompt before continuing.

Store your Bitbucket credentials:

```bash
echo "https://your-bitbucket-username:your-app-password@bitbucket.org" \
    > /root/.config/gh/.git-credentials
```

Write a gitconfig pointing to that file (saved to the host via the volume mount):

```bash
cat > /root/.config/gh/.gitconfig << 'EOF'
[credential]
    helper = store --file /root/.config/gh/.git-credentials
[user]
    name = Your Name
    email = your-work-email@company.com
EOF
```

Symlink the gitconfig to where git expects it by default:

```bash
ln -s /root/.config/gh/.gitconfig /root/.gitconfig
```

Verify git can reach Bitbucket without any prompts:

```bash
git ls-remote https://bitbucket.org/your-workspace/your-repo.git
```

```bash
exit
```

Both `.git-credentials` and `.gitconfig` are saved to `~/.config/gh-work/` on the host. The symlink at `/root/.gitconfig` → `/root/.config/gh/.gitconfig` means git finds credentials automatically in every work container without any extra env vars.

Your tokens now live on the host in separate directories per account. They are never written into an image layer. Account separation is handled by which credential directories you mount at runtime (see Section 13 for the `new-project.sh` launcher).

### Verify Account Switching

Before proceeding, verify that both accounts work independently.

Test personal:

```bash
docker run -it --rm \
    -v ~/.claude-personal:/root/.claude:ro \
    claude-base bash -c "claude --version && echo 'Personal auth OK'"
```

Test work:

```bash
docker run -it --rm \
    -v ~/.claude-work:/root/.claude:ro \
    claude-base bash -c "claude --version && echo 'Work auth OK'"
```

---

## 10. Install the Orchestrator

The orchestrator is a Python script (`orchestrator.py`) that runs on the host and drives the entire pipeline. It calls Claude Code as a subprocess and Ollama as an HTTP API — no containers required for the orchestration layer itself.

### Install Node.js and Claude Code on the Host

Claude Code needs to be installed on the host (not just inside Docker) so the orchestrator can call it directly.

Install Node.js:

```bash
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
```

Configure npm to install globals in your home directory (avoids permission errors):

```bash
mkdir -p ~/.npm-global
npm config set prefix ~/.npm-global
echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
```

Install Claude Code:

```bash
npm install -g @anthropic-ai/claude-code
```

Verify:

```bash
claude --version
```

### Install Python Dependencies

```bash
python3 -m venv ~/orchestrator/.venv
~/orchestrator/.venv/bin/pip install httpx
```

Verify:

```bash
~/orchestrator/.venv/bin/python -c "import httpx; print('✓ httpx installed')"
```

### Verify Claude Code CLI Flags

Before installing the orchestrator, confirm how Claude Code's non-interactive mode works. Run:

```bash
claude --version
# Expected: @anthropic-ai/claude-code@X.Y.Z

claude --help
```

Look for flags related to non-interactive/print mode. The orchestrator assumes the following invocation pattern:

```bash
claude --dangerously-skip-permissions --print -p "your prompt"
```

If `--print` or `-p` are not the correct flags, you'll need to update the `run_claude()` function in the orchestrator script. Common alternatives might be `--no-interactive`, `--output`, or `--message`. Check the [Claude Code documentation](https://docs.anthropic.com/en/docs/claude-code) for the current interface.

### Verify Account Switching via Environment Variables

The orchestrator switches accounts by setting `CLAUDE_CONFIG_DIR` and `HOME` environment variables. First, set up the credentials directory structure. Fix ownership of the Docker-created directories (they're owned by root):

```bash
sudo chown -R $USER:$USER ~/.claude-personal/
sudo chown -R $USER:$USER ~/.claude-work/
```

Copy your host credentials to the personal account directory:

```bash
cp ~/.claude/.credentials.json ~/.claude-personal/
```

Now verify that `CLAUDE_CONFIG_DIR` works:

```bash
CLAUDE_CONFIG_DIR=~/.claude-personal claude --dangerously-skip-permissions --print -p "say hello"
```

If that works (responds with a greeting), you're good. If it fails with "Execution error", `CLAUDE_CONFIG_DIR` isn't respected by your version of Claude Code — try the `HOME` override fallback instead:

```bash
HOME=$(mktemp -d) && cp -r ~/.claude-personal/* $HOME/.claude/ 2>/dev/null; claude --dangerously-skip-permissions --print -p "say hello"
```

The orchestrator includes both approaches in its `run_claude()` function and falls back automatically.

### Install the Script

```bash
mkdir -p ~/orchestrator
nano ~/orchestrator/orchestrator.py
```

Paste the script below, then save (`Ctrl+X`, `Y`, `Enter`). Nano may show a warning: "You are about to paste text that is longer than 5 KiB" — this is normal, just click **Paste anyway**.

```bash
chmod +x ~/orchestrator/orchestrator.py
```

#### `orchestrator.py`

```python
#!/usr/bin/env python3
"""
AI Dev Orchestrator
-------------------
Drives a Claude Code + local LLM multi-agent development pipeline.

Usage:
    python orchestrator.py --source prompt:"fix the login bug" [options]
    python orchestrator.py --source file:task.md [options]
    python orchestrator.py --source github [options]

Options:
    --source        Task source (required). One of:
                      prompt:"your task description"
                      file:/path/to/task.md
                      github   (picks next open issue from project board)
    --project-dir   Path to the project root (default: current directory)
    --repo          GitHub repo to clone if --project-dir doesn't exist yet.
                    Format: owner/repo  e.g. --repo acme/my-api
                    If --project-dir already contains a cloned repo, this is ignored.
    --agents        Max parallel Ollama agents (default: 2, increase on Mac Mini)
    --model         Ollama model to use (default: deepseek-coder:6.7b)
    --account       Claude account to use: personal or work (default: personal)
    --dry-run       Plan and show subtasks without executing agents or committing
    --no-pr         Skip PR creation (commit only)
"""

import argparse
import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    import httpx
except ImportError:
    print("ERROR: httpx is required.")
    print("  Run: ~/orchestrator/.venv/bin/pip install httpx")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────

OLLAMA_BASE_URL = "http://localhost:11434"
CLAUDE_TIMEOUT = 300   # seconds to wait for a Claude Code subprocess
AGENT_TIMEOUT  = 180   # seconds to wait for a single Ollama agent
MAX_RETRIES    = 1     # how many times to retry a broken agent response

# ── IMPORTANT: Claude Code CLI flags ──
# These flags MUST match your installed version of Claude Code.
# Run `claude --help` to verify. Update these if the flags differ.
CLAUDE_CMD     = "claude"
CLAUDE_FLAGS   = ["--dangerously-skip-permissions", "--print"]
CLAUDE_PROMPT_FLAG = "-p"  # flag that accepts the prompt string

# Colours for terminal output
GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
BLUE   = "\033[94m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

def log(msg: str, colour: str = RESET) -> None:
    print(f"{colour}{msg}{RESET}", flush=True)

def log_phase(title: str) -> None:
    print(f"\n{BOLD}{BLUE}{'─'*60}{RESET}")
    print(f"{BOLD}{BLUE}  {title}{RESET}")
    print(f"{BOLD}{BLUE}{'─'*60}{RESET}\n", flush=True)

# ── Data model ───────────────────────────────────────────────────────

@dataclass
class Subtask:
    id: int
    description: str
    files_to_write: list[str]
    files_to_read: list[str]
    complexity: str = "standard"    # "simple" | "standard" | "complex"
    status: str = "pending"         # pending | running | done | failed
    output: str = ""
    retries: int = 0

@dataclass
class Plan:
    branch_name: str
    subtasks: list[Subtask]
    self_tasks: list[str] = field(default_factory=list)

@dataclass
class TaskSource:
    kind: str          # "prompt" | "file" | "github"
    description: str
    github_issue_number: Optional[int] = None
    github_issue_url: Optional[str] = None

# ── Repo cloning ─────────────────────────────────────────────────────

def ensure_repo_cloned(project_dir: Path, repo: Optional[str], account: str) -> None:
    """
    Clone the GitHub repo into project_dir if it isn't already a git repo.
    repo format: "owner/repo-name"
    Does nothing if project_dir already contains a .git directory.
    """
    git_dir = project_dir / ".git"

    if git_dir.exists():
        log(f"  ✓ Repo already cloned at {project_dir}", GREEN)
        return

    if not repo:
        if project_dir.exists() and any(project_dir.iterdir()):
            log(f"  ⚠ {project_dir} exists but is not a git repo. Proceeding anyway.", YELLOW)
            return
        log("ERROR: --project-dir does not exist and --repo was not provided.", RED)
        log("  Either clone the repo manually, or pass --repo owner/repo-name", YELLOW)
        sys.exit(1)

    if "/" not in repo or repo.count("/") != 1:
        log(f"ERROR: --repo must be in owner/repo format, got: {repo!r}", RED)
        sys.exit(1)

    env = _build_env(account)
    project_dir.parent.mkdir(parents=True, exist_ok=True)

    log(f"  Cloning {repo} → {project_dir} ...", BLUE)
    result = subprocess.run(
        ["gh", "repo", "clone", repo, str(project_dir)],
        capture_output=True, text=True, env=env
    )
    if result.returncode != 0:
        log(f"ERROR: Failed to clone {repo}", RED)
        log(result.stderr, YELLOW)
        sys.exit(1)

    log(f"  ✓ Cloned {repo}", GREEN)

# ── Task source resolution ───────────────────────────────────────────

def resolve_task_source(source_arg: str, project_dir: Path) -> TaskSource:
    """Parse --source argument and return a resolved TaskSource."""

    if source_arg.startswith("prompt:"):
        description = source_arg[len("prompt:"):]
        if not description.strip():
            log("ERROR: --source prompt: requires a non-empty description.", RED)
            sys.exit(1)
        return TaskSource(kind="prompt", description=description.strip())

    if source_arg.startswith("file:"):
        path_str = source_arg[len("file:"):]
        task_file = Path(path_str) if Path(path_str).is_absolute() else project_dir / path_str
        if not task_file.exists():
            log(f"ERROR: Task file not found: {task_file}", RED)
            sys.exit(1)
        description = task_file.read_text().strip()
        log(f"Loaded task from {task_file}", GREEN)
        return TaskSource(kind="file", description=description)

    if source_arg.startswith("github-plan:"):
        description = source_arg[len("github-plan:"):]
        if not description.strip():
            log("ERROR: --source github-plan: requires a non-empty description.", RED)
            sys.exit(1)
        return TaskSource(kind="github-plan", description=description.strip())
    
    if source_arg.startswith("tasks-plan:"):
        description = source_arg[len("tasks-plan:"):]
        if not description.strip():
            log("ERROR: --source tasks-plan: requires a non-empty description.", RED)
            sys.exit(1)
        return TaskSource(kind="tasks-plan", description=description.strip())
    
    if source_arg.startswith("both-plan:"):
        description = source_arg[len("both-plan:"):]
        if not description.strip():
            log("ERROR: --source both-plan: requires a non-empty description.", RED)
            sys.exit(1)
        return TaskSource(kind="both-plan", description=description.strip())

    log(f"ERROR: Unknown --source format: {source_arg!r}", RED)
    log("Expected: prompt:\"...\", file:path, github, github-plan:\"...\", tasks-plan:\"...\", or both-plan:\"...\"", YELLOW)
    sys.exit(1)


def resolve_github_task(project_dir: Path, account: str, repo: Optional[str] = None, issue_number: Optional[int] = None) -> TaskSource:
    """
    Fetch a GitHub issue and mark it in progress.
    If issue_number is provided, fetches that specific issue.
    Otherwise, fetches the first open issue.
    """
    log("Fetching GitHub issue...", BLUE)

    gh_creds = Path.home() / f".config/gh-{account}"

    if issue_number:
        # Fetch specific issue
        result = subprocess.run(
            ["docker", "run", "--rm",
             "-v", f"{gh_creds}:/root/.config/gh:ro",
             "-v", f"{project_dir}:/workspace",
             "-w", "/workspace",
             "claude-base",
             "sh", "-c",
             f"git config --global --add safe.directory /workspace && gh issue view {issue_number} --json number,title,body,url,state"],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            log(f"ERROR: Could not fetch issue #{issue_number}.", RED)
            log(result.stderr, YELLOW)
            sys.exit(1)
        
        try:
            issue = json.loads(result.stdout.strip())
        except json.JSONDecodeError:
            log("ERROR: Could not parse GitHub issue response.", RED)
            sys.exit(1)
        
        if issue.get("state") != "open":
            log(f"ERROR: Issue #{issue_number} is {issue.get('state')}, not open.", RED)
            sys.exit(1)
    else:
        # Fetch first open issue
        result = subprocess.run(
            ["docker", "run", "--rm",
             "-v", f"{gh_creds}:/root/.config/gh:ro",
             "-v", f"{project_dir}:/workspace",
             "-w", "/workspace",
             "claude-base",
             "sh", "-c",
             "git config --global --add safe.directory /workspace && gh issue list --state open --limit 1 --json number,title,body,url --jq '.[0]'"],
            capture_output=True, text=True
        )
        if result.returncode != 0 or not result.stdout.strip():
            log("ERROR: Could not fetch GitHub issues.", RED)
            log(result.stderr, YELLOW)
            sys.exit(1)

        try:
            issue = json.loads(result.stdout.strip())
        except json.JSONDecodeError:
            log("ERROR: Could not parse GitHub issue response.", RED)
            sys.exit(1)

    number = issue["number"]
    title  = issue["title"]
    body   = issue.get("body") or ""
    url    = issue["url"]

    description = f"# {title}\n\n{body}".strip()
    log(f"Picked up issue #{number}: {title}", GREEN)
    log(f"  {url}", BLUE)

    # Ensure the "in-progress" label exists (create if missing, ignore errors)
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh label create in-progress --description 'Work in progress' --color FBCA04 2>/dev/null || true"],
        capture_output=True
    )

    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue edit {number} --add-label in-progress"],
        capture_output=True
    )
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue comment {number} --body '🤖 Orchestrator picked up this issue. Work in progress.'"],
        capture_output=True
    )

    return TaskSource(
        kind="github",
        description=description,
        github_issue_number=number,
        github_issue_url=url,
    )


def create_github_issues_from_prompt(prompt: str, project_dir: Path, account: str) -> TaskSource:
    """
    Use Claude to break a prompt into multiple GitHub issues, create them,
    then return the first issue as a TaskSource.
    """
    log("Breaking prompt into GitHub issues via Claude...", BLUE)
    
    # Ask Claude to break the prompt into issues
    issue_plan_prompt = f"""Break this feature request into a list of GitHub issues.

Feature request:
{prompt}

Respond with ONLY a JSON array of issues. Each issue should have:
- "title": A concise title
- "body": A detailed description with acceptance criteria

Example format:
[
  {{"title": "Set up project scaffolding", "body": "Create the basic React app with Vite..."}},
  {{"title": "Build tank management UI", "body": "Create forms for adding/editing tanks..."}}
]

Respond with ONLY the JSON array, no other text."""

    env = _build_env(account)
    result = subprocess.run(
        [CLAUDE_CMD, *CLAUDE_FLAGS, CLAUDE_PROMPT_FLAG, issue_plan_prompt],
        capture_output=True, text=True, env=env, cwd=project_dir
    )
    
    if result.returncode != 0:
        log("ERROR: Claude failed to generate issue plan.", RED)
        sys.exit(1)
    
    # Parse JSON from Claude's response
    try:
        # Strip markdown fences if present
        response = result.stdout.strip()
        if response.startswith("```"):
            lines = response.split("\n")
            response = "\n".join([l for l in lines if not l.startswith("```")])
        issues = json.loads(response)
    except json.JSONDecodeError as e:
        log(f"ERROR: Could not parse issue list from Claude: {e}", RED)
        log(f"Raw response: {result.stdout[:500]}", YELLOW)
        sys.exit(1)
    
    if not isinstance(issues, list) or len(issues) == 0:
        log("ERROR: Claude returned an empty or invalid issue list.", RED)
        sys.exit(1)
    
    log(f"  ✓ Claude generated {len(issues)} issues", GREEN)
    
    # Create the label if it doesn't exist
    gh_creds = Path.home() / f".config/gh-{account}"
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh label create orchestrator-generated --description 'Created by orchestrator' --color 0366d6 2>/dev/null || true"],
        capture_output=True
    )
    
    # Fetch existing orchestrator-generated issues to avoid duplicates
    existing_result = subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh issue list --label orchestrator-generated --state all --json number,title,state"],
        capture_output=True, text=True
    )
    
    def normalize_title(title):
        """Normalize title for fuzzy matching: lowercase, remove punctuation, strip extra spaces"""
        import string
        normalized = title.lower()
        normalized = normalized.translate(str.maketrans('', '', string.punctuation))
        normalized = ' '.join(normalized.split())
        return normalized
    
    existing_issues = {}
    existing_normalized = {}
    if existing_result.returncode == 0 and existing_result.stdout.strip():
        try:
            for existing in json.loads(existing_result.stdout.strip()):
                title = existing["title"]
                normalized = normalize_title(title)
                existing_issues[title] = {
                    "number": existing["number"],
                    "state": existing["state"]
                }
                existing_normalized[normalized] = title
        except json.JSONDecodeError:
            pass
    
    # Create or update each issue via gh CLI in Docker
    created_numbers = []
    
    for i, issue in enumerate(issues, 1):
        title = issue.get("title", f"Task {i}")
        body = issue.get("body", "")
        
        # Check if issue already exists (exact or fuzzy match)
        normalized_title = normalize_title(title)
        matched_title = None
        
        if title in existing_issues:
            matched_title = title
        elif normalized_title in existing_normalized:
            matched_title = existing_normalized[normalized_title]
        
        if matched_title:
            existing = existing_issues[matched_title]
            issue_number = existing["number"]
            
            # Update the body
            update_result = subprocess.run(
                ["docker", "run", "--rm",
                 "-v", f"{gh_creds}:/root/.config/gh:ro",
                 "-v", f"{project_dir}:/workspace",
                 "-w", "/workspace",
                 "claude-base",
                 "sh", "-c",
                 f"git config --global --add safe.directory /workspace && gh issue edit {issue_number} --body {shlex.quote(body)}"],
                capture_output=True, text=True
            )
            
            if update_result.returncode == 0:
                created_numbers.append(issue_number)
                log(f"  ✓ Updated issue #{issue_number}: {title}", GREEN)
            else:
                log(f"  ✗ Failed to update issue #{issue_number}: {title}", RED)
                log(f"    {update_result.stderr.strip()}", YELLOW)
        else:
            # Create new issue
            create_result = subprocess.run(
                ["docker", "run", "--rm",
                 "-v", f"{gh_creds}:/root/.config/gh:ro",
                 "-v", f"{project_dir}:/workspace",
                 "-w", "/workspace",
                 "claude-base",
                 "sh", "-c",
                 f"git config --global --add safe.directory /workspace && gh issue create --title {shlex.quote(title)} --body {shlex.quote(body)} --label orchestrator-generated"],
                capture_output=True, text=True
            )
            
            if create_result.returncode == 0:
                # Extract issue number from URL (last part of the output URL)
                issue_url = create_result.stdout.strip()
                issue_number = int(issue_url.split("/")[-1])
                created_numbers.append(issue_number)
                log(f"  ✓ Created issue #{issue_number}: {title}", GREEN)
            else:
                log(f"  ✗ Failed to create issue: {title}", RED)
            log(f"    {create_result.stderr.strip()}", YELLOW)
    
    if not created_numbers:
        log("ERROR: No issues were created.", RED)
        sys.exit(1)
    
    # Now pick up the first issue and return it as a TaskSource
    first_issue_number = created_numbers[0]
    log(f"\nPicking up issue #{first_issue_number} for execution...", BLUE)
    
    # Fetch the first issue details via Docker
    fetch_result = subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue view {first_issue_number} --json number,title,body,url"],
        capture_output=True, text=True
    )
    
    if fetch_result.returncode != 0:
        log("ERROR: Could not fetch first issue.", RED)
        sys.exit(1)
    
    issue_data = json.loads(fetch_result.stdout.strip())
    title = issue_data.get("title", "")
    body = issue_data.get("body", "")
    url = issue_data.get("url", "")
    
    description = f"{title}\n\n{body}".strip()
    
    # Mark it in-progress via Docker
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh label create in-progress --description 'Work in progress' --color FBCA04"],
        capture_output=True
    )
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue edit {first_issue_number} --add-label in-progress"],
        capture_output=True
    )
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue comment {first_issue_number} --body '🤖 Orchestrator picked up this issue. Work in progress.'"],
        capture_output=True
    )
    
    return TaskSource(
        kind="github",
        description=description,
        github_issue_number=first_issue_number,
        github_issue_url=url,
    )


def create_tasks_md_from_prompt(prompt: str, project_dir: Path, account: str) -> TaskSource:
    """
    Use Claude to break a prompt into tasks, write to tasks.md,
    then return the first task as a TaskSource.
    """
    log("Breaking prompt into tasks via Claude...", BLUE)
    
    # Ask Claude to break the prompt into tasks
    task_plan_prompt = f"""Break this feature request into a numbered list of tasks.

Feature request:
{prompt}

Respond with ONLY a JSON array of tasks. Each task should have:
- "title": A concise title
- "description": A detailed description

Example format:
[
  {{"title": "Set up project scaffolding", "description": "Create the basic React app with Vite and TypeScript..."}},
  {{"title": "Build tank management UI", "description": "Create forms for adding/editing tanks with validation..."}}
]

Respond with ONLY the JSON array, no other text."""

    env = _build_env(account)
    result = subprocess.run(
        [CLAUDE_CMD, *CLAUDE_FLAGS, CLAUDE_PROMPT_FLAG, task_plan_prompt],
        capture_output=True, text=True, env=env, cwd=project_dir
    )
    
    if result.returncode != 0:
        log("ERROR: Claude failed to generate task plan.", RED)
        sys.exit(1)
    
    # Parse JSON from Claude's response
    try:
        response = result.stdout.strip()
        if response.startswith("```"):
            lines = response.split("\n")
            response = "\n".join([l for l in lines if not l.startswith("```")])
        tasks = json.loads(response)
    except json.JSONDecodeError as e:
        log(f"ERROR: Could not parse task list from Claude: {e}", RED)
        log(f"Raw response: {result.stdout[:500]}", YELLOW)
        sys.exit(1)
    
    if not isinstance(tasks, list) or len(tasks) == 0:
        log("ERROR: Claude returned an empty or invalid task list.", RED)
        sys.exit(1)
    
    log(f"  ✓ Claude generated {len(tasks)} tasks", GREEN)
    
    # Write tasks.md
    tasks_file = project_dir / "tasks.md"
    with open(tasks_file, "w") as f:
        f.write(f"# Feature: {prompt[:100]}...\n\n")
        f.write("## Tasks\n\n")
        for i, task in enumerate(tasks, 1):
            title = task.get("title", f"Task {i}")
            description = task.get("description", "")
            f.write(f"### {i}. {title}\n\n")
            f.write(f"{description}\n\n")
            f.write(f"Status: ⬜ Not started\n\n")
            f.write("---\n\n")
    
    log(f"  ✓ Wrote {tasks_file}", GREEN)
    
    # Return first task
    first_task = tasks[0]
    title = first_task.get("title", "Task 1")
    description = first_task.get("description", "")
    
    return TaskSource(
        kind="prompt",
        description=f"{title}\n\n{description}".strip()
    )


def create_both_from_prompt(prompt: str, project_dir: Path, account: str) -> TaskSource:
    """
    Use Claude to break a prompt into tasks, create GitHub issues AND tasks.md,
    then return the first task.
    """
    log("Breaking prompt into tasks via Claude...", BLUE)
    
    # Ask Claude to break the prompt into tasks
    task_plan_prompt = f"""Break this feature request into a numbered list of tasks.

Feature request:
{prompt}

Respond with ONLY a JSON array of tasks. Each task should have:
- "title": A concise title  
- "body": A detailed description with acceptance criteria

Example format:
[
  {{"title": "Set up project scaffolding", "body": "Create the basic React app with Vite..."}},
  {{"title": "Build tank management UI", "body": "Create forms for adding/editing tanks..."}}
]

Respond with ONLY the JSON array, no other text."""

    env = _build_env(account)
    result = subprocess.run(
        [CLAUDE_CMD, *CLAUDE_FLAGS, CLAUDE_PROMPT_FLAG, task_plan_prompt],
        capture_output=True, text=True, env=env, cwd=project_dir
    )
    
    if result.returncode != 0:
        log("ERROR: Claude failed to generate task plan.", RED)
        sys.exit(1)
    
    # Parse JSON
    try:
        response = result.stdout.strip()
        if response.startswith("```"):
            lines = response.split("\n")
            response = "\n".join([l for l in lines if not l.startswith("```")])
        tasks = json.loads(response)
    except json.JSONDecodeError as e:
        log(f"ERROR: Could not parse task list from Claude: {e}", RED)
        sys.exit(1)
    
    if not isinstance(tasks, list) or len(tasks) == 0:
        log("ERROR: Claude returned an empty or invalid task list.", RED)
        sys.exit(1)
    
    log(f"  ✓ Claude generated {len(tasks)} tasks", GREEN)
    
    # Write tasks.md
    tasks_file = project_dir / "tasks.md"
    with open(tasks_file, "w") as f:
        f.write(f"# Feature: {prompt[:100]}...\n\n")
        f.write("## Tasks\n\n")
        for i, task in enumerate(tasks, 1):
            title = task.get("title", f"Task {i}")
            body = task.get("body", "")
            f.write(f"### {i}. {title}\n\n")
            f.write(f"{body}\n\n")
            f.write(f"Status: ⬜ Not started\n\n")
            f.write("---\n\n")
    
    log(f"  ✓ Wrote {tasks_file}", GREEN)
    
    # Create GitHub issues
    gh_creds = Path.home() / f".config/gh-{account}"
    
    # Create label
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh label create orchestrator-generated --description 'Created by orchestrator' --color 0366d6 2>/dev/null || true"],
        capture_output=True
    )
    
    # Fetch existing issues
    existing_result = subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh issue list --label orchestrator-generated --state all --json number,title,state"],
        capture_output=True, text=True
    )
    
    def normalize_title(title):
        """Normalize title for fuzzy matching"""
        import string
        normalized = title.lower()
        normalized = normalized.translate(str.maketrans('', '', string.punctuation))
        normalized = ' '.join(normalized.split())
        return normalized
    
    existing_issues = {}
    existing_normalized = {}
    if existing_result.returncode == 0 and existing_result.stdout.strip():
        try:
            for existing in json.loads(existing_result.stdout.strip()):
                title = existing["title"]
                normalized = normalize_title(title)
                existing_issues[title] = {"number": existing["number"], "state": existing["state"]}
                existing_normalized[normalized] = title
        except json.JSONDecodeError:
            pass
    
    # Create or update issues
    issue_numbers = []
    for i, task in enumerate(tasks, 1):
        title = task.get("title", f"Task {i}")
        body = task.get("body", "")
        
        # Check for exact or fuzzy match
        normalized_title = normalize_title(title)
        matched_title = None
        
        if title in existing_issues:
            matched_title = title
        elif normalized_title in existing_normalized:
            matched_title = existing_normalized[normalized_title]
        
        if matched_title:
            existing = existing_issues[matched_title]
            issue_number = existing["number"]
            subprocess.run(
                ["docker", "run", "--rm",
                 "-v", f"{gh_creds}:/root/.config/gh:ro",
                 "-v", f"{project_dir}:/workspace",
                 "-w", "/workspace",
                 "claude-base",
                 "sh", "-c",
                 f"git config --global --add safe.directory /workspace && gh issue edit {issue_number} --body {shlex.quote(body)}"],
                capture_output=True
            )
            issue_numbers.append(issue_number)
            log(f"  ✓ Updated issue #{issue_number}: {title}", GREEN)
        else:
            create_result = subprocess.run(
                ["docker", "run", "--rm",
                 "-v", f"{gh_creds}:/root/.config/gh:ro",
                 "-v", f"{project_dir}:/workspace",
                 "-w", "/workspace",
                 "claude-base",
                 "sh", "-c",
                 f"git config --global --add safe.directory /workspace && gh issue create --title {shlex.quote(title)} --body {shlex.quote(body)} --label orchestrator-generated"],
                capture_output=True, text=True
            )
            if create_result.returncode == 0:
                issue_url = create_result.stdout.strip()
                issue_number = int(issue_url.split("/")[-1])
                issue_numbers.append(issue_number)
                log(f"  ✓ Created issue #{issue_number}: {title}", GREEN)
    
    # Pick up first issue
    first_issue_number = issue_numbers[0]
    log(f"\nPicking up issue #{first_issue_number} for execution...", BLUE)
    
    fetch_result = subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue view {first_issue_number} --json number,title,body,url"],
        capture_output=True, text=True
    )
    
    if fetch_result.returncode != 0:
        log("ERROR: Could not fetch first issue.", RED)
        sys.exit(1)
    
    issue_data = json.loads(fetch_result.stdout.strip())
    title = issue_data.get("title", "")
    body = issue_data.get("body", "")
    url = issue_data.get("url", "")
    
    # Mark in-progress
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         "git config --global --add safe.directory /workspace && gh label create in-progress --description 'Work in progress' --color FBCA04 2>/dev/null || true"],
        capture_output=True
    )
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue edit {first_issue_number} --add-label in-progress"],
        capture_output=True
    )
    subprocess.run(
        ["docker", "run", "--rm",
         "-v", f"{gh_creds}:/root/.config/gh:ro",
         "-v", f"{project_dir}:/workspace",
         "-w", "/workspace",
         "claude-base",
         "sh", "-c",
         f"git config --global --add safe.directory /workspace && gh issue comment {first_issue_number} --body '🤖 Orchestrator picked up this issue. Work in progress.'"],
        capture_output=True
    )
    
    return TaskSource(
        kind="github",
        description=f"{title}\n\n{body}".strip(),
        github_issue_number=first_issue_number,
        github_issue_url=url,
    )

# ── Environment / account helpers ────────────────────────────────────

def _build_env(account: str) -> dict:
    """
    Build an environment dict that routes Claude Code and gh to the
    correct account's credential directory.

    Strategy: Try CLAUDE_CONFIG_DIR first. If your version of Claude Code
    doesn't respect it, switch to the HOME-override fallback by uncommenting
    the relevant lines below.
    """
    env = os.environ.copy()
    home = Path.home()

    if account == "work":
        env["CLAUDE_CONFIG_DIR"] = str(home / ".claude-work")
        env["GH_CONFIG_DIR"]     = str(home / ".config" / "gh-work")
    else:
        env["CLAUDE_CONFIG_DIR"] = str(home / ".claude-personal")
        env["GH_CONFIG_DIR"]     = str(home / ".config" / "gh-personal")

    # ── HOME-override fallback ──
    # If CLAUDE_CONFIG_DIR is not respected by your version of Claude Code,
    # uncomment the following block and comment out the CLAUDE_CONFIG_DIR
    # lines above. This creates a temporary HOME with symlinked credentials.
    # Temp directories are cleaned up automatically via atexit.
    #
    # import tempfile   # Uncomment these imports too
    # import shutil
    # import atexit
    # cred_dir = home / f".claude-{account}"
    # gh_dir   = home / f".config/gh-{account}"
    # tmp_home = Path(tempfile.mkdtemp(prefix=f"claude-{account}-"))
    # atexit.register(lambda p=tmp_home: shutil.rmtree(p, ignore_errors=True))
    # (tmp_home / ".claude").symlink_to(cred_dir)
    # (tmp_home / ".config" / "gh").mkdir(parents=True)
    # (tmp_home / ".config" / "gh").rmdir()
    # (tmp_home / ".config" / "gh").symlink_to(gh_dir)
    # env["HOME"] = str(tmp_home)

    return env

# ── Claude Code subprocess interface ─────────────────────────────────

def run_claude(
    prompt: str,
    project_dir: Path,
    account: str = "personal",
    timeout: int = CLAUDE_TIMEOUT,
    label: str = "Claude",
) -> str:
    """Run Claude Code non-interactively via the CLI. Returns stdout."""
    log(f"  → Calling {label}...", BLUE)

    env = _build_env(account)

    try:
        result = subprocess.run(
            [CLAUDE_CMD] + CLAUDE_FLAGS + [CLAUDE_PROMPT_FLAG, prompt],
            capture_output=True, text=True, cwd=project_dir,
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        log(f"  ✗ {label} timed out after {timeout}s", RED)
        return ""
    except FileNotFoundError:
        log("ERROR: `claude` CLI not found. Is Claude Code installed?", RED)
        log("  Install: npm install -g @anthropic-ai/claude-code", YELLOW)
        log("  Verify:  claude --help", YELLOW)
        sys.exit(1)

    if result.returncode != 0:
        log(f"  ✗ {label} exited with code {result.returncode}", RED)
        if result.stderr:
            log(f"  stderr: {result.stderr[:500]}", YELLOW)

    output = result.stdout.strip()
    log(f"  ✓ {label} responded ({len(output)} chars)", GREEN)
    return output


def extract_json(text: str) -> Optional[dict | list]:
    """Extract the first JSON object or array from a Claude response."""
    block_match = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.DOTALL)
    if block_match:
        try:
            return json.loads(block_match.group(1))
        except json.JSONDecodeError:
            pass

    for match in re.finditer(r"(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\[[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\])", text, re.DOTALL):
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            continue

    return None

# ── Phase 1: Planning ────────────────────────────────────────────────

def build_planning_prompt(task: TaskSource, project_dir: Path, max_agents: int) -> str:
    claude_md = project_dir / "CLAUDE.md"
    project_context = claude_md.read_text() if claude_md.exists() else "(No CLAUDE.md found)"

    try:
        tree_result = subprocess.run(
            ["find", ".", "-not", "-path", "./.git/*", "-not", "-name", ".git",
             "-maxdepth", "3", "-type", "f"],
            capture_output=True, text=True, cwd=project_dir
        )
        file_tree = tree_result.stdout.strip()[:3000]
    except Exception:
        file_tree = "(could not read directory)"

    return textwrap.dedent(f"""
        You are a senior software architect. Analyse the task below and produce a
        structured execution plan. You must respond with ONLY a JSON object — no
        prose before or after, no markdown outside the JSON block.

        ## Project Context (CLAUDE.md)
        {project_context}

        ## Project Files
        {file_tree}

        ## Task
        {task.description}

        ## Instructions
        Break the task into subtasks. Each subtask will be executed by a separate
        local LLM agent that can only read and write the files assigned to it.

        Rules:
        - No two subtasks may write to the same file. Partition carefully.
        - Assign complexity: "simple" (boilerplate, types, configs),
          "standard" (typical implementation), "complex" (tricky logic — Claude handles these)
        - Complex subtasks go in self_tasks (Claude handles them directly after agents finish)
        - Max {max_agents} parallel agent subtasks
        - branch_name must be a valid git branch name (kebab-case, no spaces)
        - files_to_write must use full relative paths from project root (e.g. "src/middleware/auth.py", not "auth.py")

        Respond with exactly this JSON structure:
        ```json
        {{
          "branch_name": "feature/short-description",
          "subtasks": [
            {{
              "id": 1,
              "description": "Implement the user authentication middleware",
              "files_to_write": ["src/middleware/auth.py"],
              "files_to_read": ["src/models/user.py", "src/config.py"],
              "complexity": "standard"
            }}
          ],
          "self_tasks": [
            "Integrate authentication middleware into the main app router",
            "Ensure test coverage for edge cases in auth flow"
          ]
        }}
        ```
    """).strip()


def parse_plan(claude_output: str) -> Optional[Plan]:
    data = extract_json(claude_output)
    if not data or not isinstance(data, dict):
        return None
    try:
        subtasks = [
            Subtask(
                id=s["id"],
                description=s["description"],
                files_to_write=s.get("files_to_write", []),
                files_to_read=s.get("files_to_read", []),
                complexity=s.get("complexity", "standard"),
            )
            for s in data.get("subtasks", [])
        ]
        return Plan(
            branch_name=data["branch_name"],
            subtasks=subtasks,
            self_tasks=data.get("self_tasks", []),
        )
    except (KeyError, TypeError) as e:
        log(f"  ✗ Failed to parse plan: {e}", RED)
        return None


def check_no_overlap(plan: Plan) -> list[str]:
    seen: dict[str, int] = {}
    conflicts = []
    for subtask in plan.subtasks:
        for f in subtask.files_to_write:
            if f in seen:
                conflicts.append(f"File '{f}' assigned to both subtask {seen[f]} and subtask {subtask.id}")
            else:
                seen[f] = subtask.id
    return conflicts

# ── Phase 2: Agent execution (Ollama) ────────────────────────────────

def build_agent_prompt(subtask: Subtask, project_dir: Path, task_description: str) -> str:
    context_blocks = []
    for rel_path in subtask.files_to_read:
        full_path = project_dir / rel_path
        if full_path.exists():
            content = full_path.read_text()[:4000]
            context_blocks.append(f"### {rel_path}\n```\n{content}\n```")
        else:
            context_blocks.append(f"### {rel_path}\n(file does not exist yet — you may need to create it)")

    context_str = "\n\n".join(context_blocks) if context_blocks else "(no context files)"
    files_to_create = "\n".join(f"  - {f}" for f in subtask.files_to_write)

    return textwrap.dedent(f"""
        You are an expert software developer. Complete the subtask below precisely.

        ## Overall Task Context
        {task_description}

        ## Your Specific Subtask
        {subtask.description}

        ## Files You Must Produce
        {files_to_create}

        ## Existing Code Context
        {context_str}

        ## Rules
        - Write complete, working code. No placeholders or TODO stubs.
        - Match the style and patterns of the existing code shown above.
        - For EACH file you must produce, output it in a fenced code block.
          The FIRST LINE of each code block MUST be a special file marker
          in this exact format (including the square brackets):

          ```python
          [FILE: src/middleware/auth.py]
          <full file content here>
          ```

        - The [FILE: path] marker must exactly match one of the paths listed
          in "Files You Must Produce" above.
        - Output ONLY the code files. No explanations, no prose.
    """).strip()


def extract_files_from_agent_output(output: str, expected_files: list[str]) -> dict[str, str]:
    """
    Extract files from agent output using [FILE: path] markers.
    Falls back to matching expected filenames if markers aren't found.
    """
    files: dict[str, str] = {}

    # Primary: look for [FILE: path] markers
    pattern = re.compile(r"```(?:\w+)?\n\[FILE:\s*(.+?)\]\n(.*?)```", re.DOTALL)
    for match in pattern.finditer(output):
        filename = match.group(1).strip()
        content = match.group(2).strip()
        files[filename] = content

    if files:
        return files

    # Fallback: try to match code blocks against expected filenames
    block_pattern = re.compile(r"```(?:\w+)?\n(.*?)```", re.DOTALL)

    for match in block_pattern.finditer(output):
        content = match.group(1)
        lines = content.splitlines()
        if not lines:
            continue

        first_line = lines[0].strip()
        # Check if first line contains a recognisable path
        for exp_path in expected_files:
            if exp_path in first_line or Path(exp_path).name in first_line:
                file_content = "\n".join(lines[1:]).strip()
                files[exp_path] = file_content
                break

    return files


def has_syntax_error(content: str, filename: str) -> Optional[str]:
    if not filename.endswith(".py"):
        return None
    try:
        compile(content, filename, "exec")
        return None
    except SyntaxError as e:
        return f"SyntaxError in {filename}: {e}"


async def run_agent(
    subtask: Subtask,
    project_dir: Path,
    task_description: str,
    model: str,
    client: httpx.AsyncClient,
) -> Subtask:
    for attempt in range(MAX_RETRIES + 1):
        if attempt > 0:
            log(f"  ↺ Retrying subtask {subtask.id} (attempt {attempt + 1})...", YELLOW)
            subtask.retries += 1

        prompt = build_agent_prompt(subtask, project_dir, task_description)
        if attempt > 0 and subtask.output:
            prompt += f"\n\n## Previous Attempt Had Errors\nYour previous output had issues. Please fix them.\nPrevious output:\n{subtask.output[:1000]}"

        log(f"  → Agent {subtask.id}: {subtask.description[:60]}...", BLUE)
        subtask.status = "running"

        try:
            response = await client.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
                timeout=AGENT_TIMEOUT,
            )
            response.raise_for_status()
            result = response.json()
            subtask.output = result.get("response", "")
        except httpx.TimeoutException:
            log(f"  ✗ Agent {subtask.id} timed out after {AGENT_TIMEOUT}s", RED)
            subtask.status = "failed"
            subtask.output = ""
            break
        except httpx.HTTPError as e:
            log(f"  ✗ Agent {subtask.id} HTTP error: {e}", RED)
            subtask.status = "failed"
            break

        files = extract_files_from_agent_output(subtask.output, subtask.files_to_write)
        errors = []
        if not files:
            errors.append("No code blocks with [FILE: path] markers found in output")
        else:
            for fname, content in files.items():
                err = has_syntax_error(content, fname)
                if err:
                    errors.append(err)

        if errors and attempt < MAX_RETRIES:
            log(f"  ✗ Agent {subtask.id} output has issues: {'; '.join(errors)}", YELLOW)
            continue

        if files:
            for rel_path, content in files.items():
                if rel_path not in subtask.files_to_write:
                    log(f"  ⚠ Agent {subtask.id} wrote undeclared file: {rel_path} — skipped", YELLOW)
                    continue
                full_path = project_dir / rel_path
                full_path.parent.mkdir(parents=True, exist_ok=True)
                full_path.write_text(content)
                log(f"  ✓ Agent {subtask.id} wrote {rel_path}", GREEN)
            subtask.status = "done"
        else:
            log(f"  ✗ Agent {subtask.id} produced no usable files (passing to Claude review)", YELLOW)
            subtask.status = "failed"

        break

    return subtask


async def run_all_agents(
    plan: Plan,
    project_dir: Path,
    task: TaskSource,
    model: str,
    max_agents: int,
) -> list[Subtask]:
    agent_subtasks = [s for s in plan.subtasks if s.complexity != "complex"]
    log(f"Running {len(agent_subtasks)} agent(s) (max parallel: {max_agents})...", BOLD)

    semaphore = asyncio.Semaphore(max_agents)

    async def bounded_agent(subtask: Subtask, client: httpx.AsyncClient) -> Subtask:
        async with semaphore:
            return await run_agent(subtask, project_dir, task.description, model, client)

    async with httpx.AsyncClient() as client:
        # Verify Ollama is reachable
        try:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
            resp.raise_for_status()
        except Exception:
            log("ERROR: Cannot reach Ollama at localhost:11434. Is it running?", RED)
            log("  Check: systemctl status ollama", YELLOW)
            sys.exit(1)

        # Verify the model is available
        try:
            resp = await client.post(
                f"{OLLAMA_BASE_URL}/api/show",
                json={"name": model}, timeout=10
            )
            if resp.status_code != 200:
                log(f"ERROR: Model '{model}' not found in Ollama.", RED)
                log(f"  Available models:", YELLOW)
                tags_resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
                for m in tags_resp.json().get("models", []):
                    log(f"    - {m['name']}", YELLOW)
                log(f"  To install: ollama pull {model}", YELLOW)
                sys.exit(1)
        except Exception as e:
            log(f"WARNING: Could not verify model '{model}': {e}", YELLOW)

        results = await asyncio.gather(
            *[bounded_agent(s, client) for s in agent_subtasks],
            return_exceptions=False,
        )

    return list(results)

# ── Phase 3: Claude review ───────────────────────────────────────────

def get_git_diff(project_dir: Path) -> str:
    """Get the diff of uncommitted changes. Handles repos with no commits."""
    # Check if HEAD exists (repo may have no commits yet)
    head_check = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, cwd=project_dir
    )
    diff_cmd = ["git", "diff", "HEAD"] if head_check.returncode == 0 else ["git", "diff"]
    result = subprocess.run(
        diff_cmd, capture_output=True, text=True, cwd=project_dir
    )
    return result.stdout[:8000]


def build_review_prompt(
    task: TaskSource,
    plan: Plan,
    completed_subtasks: list[Subtask],
    project_dir: Path,
) -> str:
    diff = get_git_diff(project_dir)
    failed = [s for s in completed_subtasks if s.status == "failed"]
    failed_str = "\n".join(f"- Subtask {s.id}: {s.description}" for s in failed) if failed else "None"
    self_tasks_str = "\n".join(f"- {t}" for t in plan.self_tasks) if plan.self_tasks else "None"

    return textwrap.dedent(f"""
        You are a senior engineer reviewing and completing an AI-assisted implementation.

        ## Original Task
        {task.description}

        ## What Local LLM Agents Implemented
        {chr(10).join(f'- Subtask {s.id}: {s.description} [{s.status}]' for s in completed_subtasks)}

        ## Failed Subtasks (you must implement these yourself)
        {failed_str}

        ## Tasks Reserved for You
        {self_tasks_str}

        ## Current Git Diff (agent output)
        ```diff
        {diff if diff else "(no changes yet)"}
        ```

        ## Your Instructions
        1. Review the diff above. Fix any bugs, style issues, or logical errors.
        2. Implement any failed subtasks directly.
        3. Complete all reserved tasks listed above.
        4. Run the test suite if one exists. Fix any failures.
        5. Do NOT commit yet. Just make the code correct and complete.

        When done, output a brief summary of what you changed.
    """).strip()


def build_commit_prompt(
    task: TaskSource,
    plan: Plan,
    review_summary: str,
    project_dir: Path,
) -> str:
    issue_str = ""
    if task.github_issue_number:
        issue_str = f"\nCloses #{task.github_issue_number}"

    return textwrap.dedent(f"""
        The implementation is complete and reviewed. Now commit and create a PR.

        ## Task
        {task.description}

        ## Branch
        {plan.branch_name}

        ## Review Summary
        {review_summary}

        ## Instructions
        1. Stage all changes: `git add -A`
        2. Commit with a clear, descriptive message summarising what changed.
           Format: `<type>: <short description>`
           Types: feat, fix, refactor, test, docs, chore
        3. Push the branch: `git push -u origin {plan.branch_name}`
        4. Create a PR using `gh pr create` with:
           - A descriptive title
           - A body listing what was implemented and how
           - Note which parts were agent-generated vs directly implemented{issue_str}

        Do all of this now.
    """).strip()

# ── Git helpers ──────────────────────────────────────────────────────

def git_ensure_clean(project_dir: Path) -> None:
    """Verify the working tree is clean before creating a branch."""
    result = subprocess.run(
        ["git", "status", "--porcelain"],
        capture_output=True, text=True, cwd=project_dir
    )
    if result.stdout.strip():
        log("ERROR: Working tree has uncommitted changes.", RED)
        log("  Commit or stash your changes before running the orchestrator.", YELLOW)
        log("  Dirty files:", YELLOW)
        for line in result.stdout.strip().splitlines()[:10]:
            log(f"    {line}", YELLOW)
        sys.exit(1)


def git_create_branch(branch_name: str, project_dir: Path) -> bool:
    # Check if branch exists
    check_result = subprocess.run(
        ["git", "rev-parse", "--verify", branch_name],
        capture_output=True, text=True, cwd=project_dir
    )
    
    # If branch exists, append timestamp
    if check_result.returncode == 0:
        from datetime import datetime
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        branch_name = f"{branch_name}-{timestamp}"
        log(f"  Branch already exists, using: {branch_name}", YELLOW)
    
    result = subprocess.run(
        ["git", "checkout", "-b", branch_name],
        capture_output=True, text=True, cwd=project_dir
    )
    if result.returncode != 0:
        log(f"  ✗ Could not create branch '{branch_name}': {result.stderr.strip()}", RED)
        return False
    log(f"  ✓ Created branch: {branch_name}", GREEN)
    return True

# ── Main orchestration pipeline ──────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="AI Dev Orchestrator — Claude Code + Local LLM multi-agent pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--source",      required=True,  help='Task source: prompt:"...", file:path, or github')
    parser.add_argument("--project-dir", default=".",    help="Project root directory (default: current dir)")
    parser.add_argument("--repo",        default=None,   help="GitHub repo to clone if project-dir doesn't exist (owner/repo)")
    parser.add_argument("--issue",       type=int, default=None, help="Specific GitHub issue number to work on (only with --source github)")
    parser.add_argument("--agents",      type=int, default=2, help="Max parallel Ollama agents (default: 2, increase on Mac Mini)")
    parser.add_argument("--model",       default="deepseek-coder:6.7b", help="Ollama model name")
    parser.add_argument("--account",     default="personal", choices=["personal", "work"])
    parser.add_argument("--dry-run",     action="store_true", help="Plan only — don't run agents or commit")
    parser.add_argument("--no-pr",       action="store_true", help="Commit but skip PR creation")
    args = parser.parse_args()

    project_dir = Path(args.project_dir).resolve()

    # ── Step 0: Clone repo if needed ─────────────────────────────────
    if args.source == "github" or args.repo:
        log_phase("STEP 0 / 5 — Ensuring Repo is Cloned")
        ensure_repo_cloned(project_dir, args.repo, args.account)

    if not project_dir.exists():
        log(f"ERROR: Project directory not found: {project_dir}", RED)
        sys.exit(1)

    start_time = time.time()
    log(f"\n{BOLD}AI Dev Orchestrator{RESET}", BOLD)
    log(f"  Project:  {project_dir}")
    log(f"  Source:   {args.source}")
    if args.repo:
        log(f"  Repo:     {args.repo}")
    log(f"  Model:    {args.model}")
    log(f"  Agents:   {args.agents}")
    log(f"  Account:  {args.account}")
    if args.dry_run:
        log(f"  Mode:     DRY RUN (no execution, no commits)", YELLOW)

    # ── Step 1: Resolve task ─────────────────────────────────────────
    log_phase("STEP 1 / 5 — Resolving Task")
    if args.source == "github":
        task = resolve_github_task(project_dir, args.account, repo=args.repo, issue_number=args.issue)
    else:
        task = resolve_task_source(args.source, project_dir)
        # Route plan modes
        if task.kind == "github-plan":
            task = create_github_issues_from_prompt(task.description, project_dir, args.account)
            args.agents = 1
            log("  GitHub Plan mode: forcing --agents 1 (Claude-only execution)", YELLOW)
        elif task.kind == "tasks-plan":
            task = create_tasks_md_from_prompt(task.description, project_dir, args.account)
            args.agents = 1
            log("  Tasks Plan mode: forcing --agents 1 (Claude-only execution)", YELLOW)
        elif task.kind == "both-plan":
            task = create_both_from_prompt(task.description, project_dir, args.account)
            args.agents = 1
            log("  Both Plan mode: forcing --agents 1 (Claude-only execution)", YELLOW)
    log(f"Task: {task.description[:200]}{'...' if len(task.description) > 200 else ''}", BOLD)

    # ── Step 2: Plan ─────────────────────────────────────────────────
    log_phase("STEP 2 / 5 — Planning (Claude)")

    planning_prompt = build_planning_prompt(task, project_dir, args.agents)
    plan_output = run_claude(planning_prompt, project_dir, args.account, label="Claude Planner")

    if not plan_output:
        log("ERROR: Claude returned no output during planning.", RED)
        sys.exit(1)

    plan = parse_plan(plan_output)
    if not plan:
        log("ERROR: Could not parse plan from Claude's response.", RED)
        log("Raw output:", YELLOW)
        log(plan_output[:1000], YELLOW)
        sys.exit(1)

    conflicts = check_no_overlap(plan)
    if conflicts:
        log("⚠ Overlap detected in plan. Re-requesting from Claude...", YELLOW)
        for c in conflicts:
            log(f"  {c}", YELLOW)
        conflict_str = "\n".join(conflicts)
        retry_prompt = planning_prompt + f"\n\nYour previous plan had file assignment conflicts:\n{conflict_str}\nPlease fix the partitioning so no file is assigned to more than one subtask."
        plan_output = run_claude(retry_prompt, project_dir, args.account, label="Claude Re-Planner")
        plan = parse_plan(plan_output)
        if not plan:
            log("ERROR: Could not parse corrected plan.", RED)
            sys.exit(1)

    log(f"\n{BOLD}Plan: {plan.branch_name}{RESET}")
    log(f"  Agent subtasks: {len([s for s in plan.subtasks if s.complexity != 'complex'])}")
    log(f"  Claude tasks:   {len(plan.self_tasks) + len([s for s in plan.subtasks if s.complexity == 'complex'])}")
    for s in plan.subtasks:
        marker = "🤖" if s.complexity != "complex" else "🧠"
        log(f"  {marker} [{s.id}] {s.description[:70]}")
        log(f"       writes: {', '.join(s.files_to_write)}")

    if args.dry_run:
        log(f"\nDry run complete. Exiting without execution.", YELLOW)
        return

    # ── Step 3: Verify clean tree and create branch ──────────────────
    log_phase("STEP 3 / 5 — Creating Branch")
    git_ensure_clean(project_dir)
    if not git_create_branch(plan.branch_name, project_dir):
        sys.exit(1)

    # ── Step 4: Run agents ───────────────────────────────────────────
    log_phase("STEP 4 / 5 — Running Local LLM Agents")
    completed_subtasks = asyncio.run(
        run_all_agents(plan, project_dir, task, args.model, args.agents)
    )

    done_count   = sum(1 for s in completed_subtasks if s.status == "done")
    failed_count = sum(1 for s in completed_subtasks if s.status == "failed")
    log(f"\nAgent results: {done_count} succeeded, {failed_count} failed")

    # ── Step 5: Claude review, self-tasks, commit, PR ────────────────
    log_phase("STEP 5 / 5 — Review, Self-Tasks & Commit (Claude)")

    review_prompt = build_review_prompt(task, plan, completed_subtasks, project_dir)
    review_summary = run_claude(review_prompt, project_dir, args.account,
                                timeout=CLAUDE_TIMEOUT, label="Claude Reviewer")

    if not args.no_pr:
        commit_prompt = build_commit_prompt(task, plan, review_summary, project_dir)
        run_claude(commit_prompt, project_dir, args.account,
                   timeout=CLAUDE_TIMEOUT, label="Claude Committer")
    else:
        commit_prompt = build_commit_prompt(task, plan, review_summary, project_dir)
        commit_prompt = commit_prompt.replace(
            "4. Create a PR", "4. Skip PR creation. Just commit and push."
        )
        run_claude(commit_prompt, project_dir, args.account,
                   timeout=CLAUDE_TIMEOUT, label="Claude Committer")

    # ── Done ─────────────────────────────────────────────────────────
    elapsed = time.time() - start_time
    log(f"\n✓ Orchestration complete in {elapsed:.0f}s")
    if task.github_issue_url:
        log(f"  Issue: {task.github_issue_url}", BLUE)
    log(f"  Branch: {plan.branch_name}", BLUE)
    log(f"\nReview the PR on GitHub when ready.\n", BOLD)


if __name__ == "__main__":
    main()
```

For convenience, add an alias that uses the venv's Python:

```bash
echo 'alias orch="~/orchestrator/.venv/bin/python ~/orchestrator/orchestrator.py"' >> ~/.bashrc
source ~/.bashrc
```

### Verify the Setup

Check Claude Code is installed:

```bash
claude --version
```

Check Ollama is running and has models:

```bash
curl http://localhost:11434/api/tags
ollama list
```

Dry-run the orchestrator (plan only, no execution). Create a test project directory first:

```bash
mkdir -p ~/projects/personal/my-project
```

```bash
orch --source prompt:"add a hello world function" \
     --project-dir ~/projects/personal/my-project \
     --dry-run
```

The `--dry-run` flag runs the planning phase only and prints the proposed subtask breakdown without executing any agents or making any commits. Use it to validate the setup and preview what Claude would do before committing real work.

**If the dry run fails with a Claude CLI error**, check the output against `claude --help` and update the constants at the top of `orchestrator.py` (`CLAUDE_CMD`, `CLAUDE_FLAGS`, `CLAUDE_PROMPT_FLAG`) to match your installed version's interface.

---

## 11. The Orchestration Workflow

The orchestrator drives a five-phase pipeline. Each phase is deterministic — the script controls what happens and when; Claude and the local LLMs are workers, not controllers.

### The Pipeline

```
orchestrator.py
    │
    ├── Phase 1: TASK RESOLUTION
    │   Resolves the task from GitHub, a .md file, or a CLI prompt
    │   (GitHub: picks next open issue, moves it to "in-progress")
    │
    ├── Phase 2: PLANNING (Claude Code)
    │   Produces a JSON plan: subtasks with non-overlapping file assignments
    │   Complex subtasks are flagged for Claude to handle directly
    │   Retries automatically if file assignments overlap
    │
    ├── Phase 3: BRANCH
    │   Verifies the working tree is clean (fails if uncommitted changes exist)
    │   Creates a git feature branch (name provided by Claude in the plan)
    │
    ├── Phase 4: AGENT EXECUTION (Ollama — parallel)
    │   Runs one local LLM agent per subtask, up to --agents in parallel
    │   Each agent receives its context files and writes only its assigned files
    │   Broken output triggers one automatic retry with corrective prompt
    │   After retry, all output (good or bad) passes to Claude review
    │
    └── Phase 5: REVIEW, SELF-TASKS & COMMIT (Claude Code)
        Claude reads the git diff, fixes issues, implements complex subtasks
        Runs tests and fixes failures
        Commits, pushes branch, creates PR (linked to GitHub issue if applicable)
```

### Usage

```bash
# From a CLI prompt
orch --source prompt:"add rate limiting to the /api/login endpoint" \
     --project-dir ~/projects/work/api \
     --account work \
     --agents 2 \
     --model deepseek-coder:6.7b

# From a task file
orch --source file:~/tasks/sprint-7-task.md \
     --project-dir ~/projects/personal/my-app

# From the next open GitHub issue (repo already cloned)
orch --source github \
     --project-dir ~/projects/work/api \
     --account work

# From the next open GitHub issue (clone it first)
orch --source github \
     --project-dir ~/projects/work/api \
     --repo acme/api \
     --account work

# Dry run (plan only, no execution)
orch --source prompt:"refactor the auth module" \
     --project-dir ~/projects/personal/my-app \
     --dry-run

# Commit but skip PR creation
orch --source prompt:"fix typo in README" \
     --project-dir ~/projects/personal/my-app \
     --no-pr
```

### All Options

| Flag | Default | Description |
|---|---|---|
| `--source` | required | `prompt:"..."`, `file:path`, or `github` |
| `--project-dir` | `.` | Path to the project root |
| `--repo` | none | GitHub repo to clone if project-dir doesn't exist (`owner/repo`) |
| `--agents` | `2` | Max parallel Ollama agents (increase on Mac Mini) |
| `--model` | `deepseek-coder:6.7b` | Ollama model name |
| `--account` | `personal` | Which credential set to use (`personal` or `work`) |
| `--dry-run` | off | Plan only — no agent execution, no commits |
| `--no-pr` | off | Commit and push but skip PR creation |


### Command Builder

A visual command builder is included as a separate file at `~/orchestrator/command-builder.html`. Open it in any browser to generate `orch` commands by filling in a form. You can also access it through code-server at `http://ai-server.local:8080` by opening the file directly.

### How Agent File Isolation Works

During planning, Claude assigns each subtask a list of files it may write. The orchestrator enforces this: if an agent produces output for a file it wasn't assigned, that file is silently discarded. If Claude's plan assigns the same file to two subtasks, the orchestrator detects the conflict and asks Claude to re-partition before running any agents.

This means agents run safely in parallel — they cannot interfere with each other's work at the filesystem level.

### Limitations

- **Single-repo only.** The orchestrator currently operates on one project directory at a time. For multi-repo projects spanning two repositories, you'll need to either run the orchestrator separately per repo, or use the manual container workflow (Section 13) where Claude Code can access both repos simultaneously.
- **Agent output parsing is imperfect.** Small local LLMs sometimes deviate from the requested output format. The orchestrator includes a fallback parser, but agent tasks that produce malformed output will be flagged as failed and passed to Claude for direct implementation during the review phase. This is by design — the system degrades gracefully.

---

## 12. Orchestrator Web UI

A two-page browser UI for launching and monitoring orchestrator jobs.

- **New Job page** (`/`) — form to configure and launch orchestrator runs. Select mode, source, project, model, agents, and options, then click Run. The job starts in the background and you're redirected to the Jobs page.
- **Jobs page** (`/jobs`) — monitor all running, completed, and errored jobs. Click any job to view its live console output. Auto-refreshes every 5 seconds.

**Runs survive disconnects.** Each job runs inside its own tmux session on the server (e.g., `orch-20260218-143052-a7f3`), not as a child of the browser connection. Close your laptop, reopen the browser later — running jobs are still there. You can also SSH in and `tmux attach -t orch-JOBID` to see the live process.

**Multiple concurrent jobs.** You can launch as many jobs as your hardware can handle. Each gets its own tmux session, log file, and metadata.

### Install tmux and Flask

```bash
sudo apt install -y tmux
~/orchestrator/.venv/bin/pip install flask httpx
```

tmux keeps the orchestrator process alive independently of the browser connection. Flask powers the web UI. httpx is required by the orchestrator itself.

### Install the UI

```bash
mkdir -p ~/orchestrator/ui/templates
nano ~/orchestrator/ui/app.py
```

Paste the contents of `app.py` below, then save (`Ctrl+X`, `Y`, `Enter`).

```bash
nano ~/orchestrator/ui/templates/index.html
nano ~/orchestrator/ui/templates/jobs.html
```

Paste the contents of `index.html` and `jobs.html` below, then save each.

### Run It

```bash
orchestrator-ui
```

This is a shortcut symlinked to `/usr/local/bin/orchestrator-ui`. Access at `http://ai-server.local:7842` from any device on your network.

### Run as a Service (Auto-start on Boot)

```bash
sudo nano /etc/systemd/system/orch-ui.service
```

```ini
[Unit]
Description=Orchestrator Web UI
After=network.target

[Service]
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/orchestrator/ui
ExecStart=/home/YOUR_USERNAME/orchestrator/.venv/bin/python /home/YOUR_USERNAME/orchestrator/ui/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Replace `YOUR_USERNAME` with your actual username.

```bash
sudo systemctl enable --now orch-ui
```

Verify it's running:

```bash
sudo systemctl status orch-ui
```

### Open the Firewall Port

```bash
sudo ufw allow 7842
```

### Features

- **New Job page** (`/`) — source tabs for Prompt, File, and GitHub Issue; project dropdown auto-populated from `~/projects/personal` and `~/projects/work`; Dry run / Skip PR toggles; Plan mode with output format selection. Submitting redirects to the Jobs page
- **Jobs page** (`/jobs`) — lists all jobs with status badges (RUNNING / DONE / ERROR), project name, source summary, and relative timestamps. Click any job to view its live console output with colour-coded lines. Auto-refreshes every 5 seconds
- **Multiple concurrent jobs** — each job runs in its own tmux session (`orch-{job_id}`). No limit on concurrent runs
- **Survives disconnects** — jobs run inside tmux sessions on the server. Close your laptop, reopen the browser later — running jobs are still there. SSH in and `tmux attach -t orch-JOBID` to see the live process
- **Stop button** — appears in the job detail view for running jobs; kills the tmux session cleanly
- **Run logs** — each job's output is saved to `~/orchestrator/runs/{job_id}.log` with per-job metadata in `~/orchestrator/runs/{job_id}.json`
- **+ New Project** — creates the project directory, runs `git init`, creates a private GitHub repo via `gh`, sets the remote, and pushes an initial commit; streams output as it goes
- **↓ Clone Project** — personal account fetches your GitHub repo list via `gh`; work account fetches your Bitbucket repo list via the API using credentials from `~/.config/gh-work/.git-credentials`; clones into `~/projects/{account}/`

### app.py

See the full file at `~/orchestrator/ui/app.py`. Key routes:

- **`/`** — serves the New Job page (`index.html`)
- **`/jobs`** — serves the Jobs monitoring page (`jobs.html`)
- **`/run`** (POST) — creates a new job: generates a unique job ID, writes metadata to `~/orchestrator/runs/{job_id}.json`, launches the orchestrator inside `tmux new-session -d -s orch-{job_id}` with output piped to a log file. Returns `{"ok": true, "job_id": "..."}`
- **`/api/jobs`** (GET) — returns all jobs as a JSON array, sorted newest first. Reconciles running status with tmux (marks crashed jobs as error)
- **`/api/jobs/<id>`** (GET) — returns metadata for a single job
- **`/api/jobs/<id>/stream`** (GET, SSE) — streams the job's log file line by line, replaying from the beginning then tailing live until the job finishes
- **`/api/jobs/<id>/stop`** (POST) — kills the job's tmux session and writes a sentinel to the log file so streaming clients finish cleanly
- **`/create`** and **`/clone`** (POST, SSE) — create/clone project endpoints (unchanged)

Job data is stored in `~/orchestrator/runs/`:
- `{job_id}.json` — metadata (id, project, account, mode, source summary, command, log path, started timestamp, status)
- `{job_id}.log` — full console output

<details>
<summary>Full source (click to expand)</summary>

```python
#!/usr/bin/env python3
"""
Orchestrator Web UI
"""

import subprocess
import os
import json
import re
import shlex
import time
import glob
import secrets
import urllib.request
import base64
from datetime import datetime
from flask import Flask, render_template, request, Response, stream_with_context, jsonify

app = Flask(__name__)

ORCHESTRATOR_PATH = os.path.expanduser("~/orchestrator/orchestrator.py")
PROJECTS_BASE = os.path.expanduser("~/projects")
RUNS_DIR = os.path.expanduser("~/orchestrator/runs")

MODELS = [
    "deepseek-coder:6.7b",
    "deepseek-coder-v2:16b-lite-instruct-q4_0",
    "codellama:7b",
]

# ─── Helpers ──────────────────────────────────────────────────────────────────

def get_projects():
    projects = {"personal": [], "work": []}
    for account in ["personal", "work"]:
        path = os.path.join(PROJECTS_BASE, account)
        if os.path.isdir(path):
            for name in sorted(os.listdir(path)):
                if os.path.isdir(os.path.join(path, name)):
                    projects[account].append(name)
    return projects

def parse_git_credentials(account):
    creds_path = os.path.expanduser(f"~/.config/gh-{account}/.git-credentials")
    if not os.path.exists(creds_path):
        return None, None
    with open(creds_path) as f:
        line = f.read().strip()
    m = re.match(r'https://([^:]+):([^@]+)@', line)
    if m:
        return m.group(1), m.group(2)
    return None, None

def get_github_repos():
    try:
        result = subprocess.run(
            [
                "docker", "run", "--rm",
                "-v", os.path.expanduser("~/.config/gh-personal") + ":/root/.config/gh:ro",
                "claude-base",
                "gh", "repo", "list", "--json", "nameWithOwner",
                "--limit", "100"
            ],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0:
            return [r["nameWithOwner"] for r in json.loads(result.stdout)]
    except Exception:
        pass
    return []

def get_bitbucket_repos():
    username, password = parse_git_credentials("work")
    if not username or not password:
        return []
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    repos = []
    url = "https://api.bitbucket.org/2.0/repositories?role=member&pagelen=100"
    try:
        while url:
            req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            for r in data.get("values", []):
                repos.append(r["full_name"])
            url = data.get("next")
    except Exception:
        pass
    return sorted(repos)

# ─── Job helpers ──────────────────────────────────────────────────────────────

def generate_job_id():
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    short_hex = secrets.token_hex(2)
    return f"{timestamp}-{short_hex}"

def tmux_session_name(job_id):
    return f"orch-{job_id}"

def is_job_running(job_id):
    """Check if a job's tmux session is alive."""
    result = subprocess.run(
        ["tmux", "has-session", "-t", tmux_session_name(job_id)],
        capture_output=True
    )
    return result.returncode == 0

def get_job(job_id):
    """Read metadata for a specific job. Returns dict or None."""
    meta_path = os.path.join(RUNS_DIR, f"{job_id}.json")
    if not os.path.exists(meta_path):
        return None
    try:
        with open(meta_path) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None

def update_job_status(job_id, status):
    """Update the status field in a job's metadata file."""
    meta_path = os.path.join(RUNS_DIR, f"{job_id}.json")
    job = get_job(job_id)
    if job:
        job["status"] = status
        with open(meta_path, "w") as f:
            json.dump(job, f)

def get_all_jobs():
    """Get all jobs sorted by started time (newest first). Reconciles running status with tmux."""
    os.makedirs(RUNS_DIR, exist_ok=True)
    jobs = []
    for meta_path in glob.glob(os.path.join(RUNS_DIR, "*.json")):
        try:
            with open(meta_path) as f:
                job = json.load(f)
        except (json.JSONDecodeError, IOError):
            continue
        # Reconcile: if status says running but tmux is dead, mark as error
        if job.get("status") == "running" and not is_job_running(job["id"]):
            job["status"] = "error"
            with open(meta_path, "w") as f:
                json.dump(job, f)
        jobs.append(job)
    jobs.sort(key=lambda j: j.get("started", ""), reverse=True)
    return jobs

def stream_log(log_path, job_id):
    """Tail a log file, yielding lines. Stops on sentinel or tmux session ending."""
    for _ in range(10):
        if os.path.exists(log_path):
            break
        time.sleep(0.3)

    if not os.path.exists(log_path):
        yield "ERROR: Log file not found"
        return

    with open(log_path, "r") as f:
        while True:
            line = f.readline()
            if line:
                line = line.rstrip("\n")
                if line.startswith("__ORCH_DONE__"):
                    code = line.split(":", 1)[-1] if ":" in line else "?"
                    # Update job status
                    update_job_status(job_id, "done" if code == "0" else "error")
                    yield f"EXIT:{code}"
                    return
                yield line
            else:
                if not is_job_running(job_id):
                    time.sleep(0.5)
                    remaining = f.read()
                    for extra_line in remaining.splitlines():
                        if extra_line.startswith("__ORCH_DONE__"):
                            code = extra_line.split(":", 1)[-1] if ":" in extra_line else "?"
                            update_job_status(job_id, "done" if code == "0" else "error")
                            yield f"EXIT:{code}"
                            return
                        yield extra_line
                    update_job_status(job_id, "error")
                    yield "EXIT:1"
                    return
                time.sleep(0.3)

def stream_proc(cmd, cwd=None, scrub=None):
    env = os.environ.copy()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, cwd=cwd or os.path.expanduser("~"), env=env,
    )
    for line in proc.stdout:
        line = line.rstrip()
        if scrub:
            line = line.replace(scrub, "***")
        yield line
    proc.wait()
    yield f"EXIT:{proc.returncode}"

def is_exit(line):
    return line.startswith("EXIT:")

def exit_code(line):
    return line.split(":", 1)[1]

def sse(line):
    return f"data: {line}\n\n"

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/jobs")
def jobs_page():
    return render_template("jobs.html")

@app.route("/api/projects/<account>")
def api_projects(account):
    return jsonify(get_projects().get(account, []))

@app.route("/api/github-repos")
def api_github_repos():
    return jsonify(get_github_repos())

@app.route("/api/bitbucket-repos")
def api_bitbucket_repos():
    return jsonify(get_bitbucket_repos())

@app.route("/run", methods=["POST"])
def run():
    mode              = request.form.get("mode", "task")
    source_type       = request.form.get("source_type", "prompt")
    prompt            = request.form.get("prompt", "").strip()
    task_file         = request.form.get("task_file", "").strip()
    github_plan_prompt = request.form.get("github_plan_prompt", "").strip()
    plan_output       = request.form.get("plan_output", "github")
    account           = request.form.get("account", "personal")
    project           = request.form.get("project", "").strip()
    model             = request.form.get("model", "deepseek-coder:6.7b")
    agents            = request.form.get("agents", "2")
    dry_run           = request.form.get("dry_run") == "on"
    no_pr             = request.form.get("no_pr") == "on"

    # Plan mode overrides: Claude-only (agents=1), always create PR
    if mode == "plan":
        agents = "1"
        no_pr = False

    # Determine source based on mode and plan output format
    if mode == "plan":
        if plan_output == "tasks":
            source = f"tasks-plan:{github_plan_prompt}"
        elif plan_output == "both":
            source = f"both-plan:{github_plan_prompt}"
        else:  # github
            source = f"github-plan:{github_plan_prompt}"
    elif source_type == "prompt":
        source = f"prompt:{prompt}"
    elif source_type == "file":
        source = f"file:{task_file}"
    else:
        source = "github"

    # Build a short summary of the source for display
    if mode == "plan":
        source_summary = f"plan: {github_plan_prompt[:80]}"
    elif source_type == "prompt":
        source_summary = f"prompt: {prompt[:80]}"
    elif source_type == "file":
        source_summary = f"file: {task_file}"
    else:
        source_summary = "github issue"

    project_dir = os.path.join(PROJECTS_BASE, account, project)

    cmd = [os.path.expanduser("~/orchestrator/.venv/bin/python"), ORCHESTRATOR_PATH,
           "--source", source, "--project-dir", project_dir,
           "--account", account, "--agents", agents]

    # Only add --model if not in plan mode (plan mode is Claude-only, no local LLM)
    if mode != "plan":
        cmd.extend(["--model", model])

    if dry_run: cmd.append("--dry-run")
    if no_pr:   cmd.append("--no-pr")

    # Set up job
    os.makedirs(RUNS_DIR, exist_ok=True)
    job_id = generate_job_id()
    log_path = os.path.join(RUNS_DIR, f"{job_id}.log")
    cmd_str = " ".join(shlex.quote(c) for c in cmd)
    session = tmux_session_name(job_id)

    # Write job metadata
    meta_path = os.path.join(RUNS_DIR, f"{job_id}.json")
    with open(meta_path, "w") as f:
        json.dump({
            "id": job_id,
            "project": project,
            "account": account,
            "mode": mode,
            "source_summary": source_summary,
            "cmd": cmd_str,
            "log": log_path,
            "started": datetime.now().isoformat(),
            "status": "running",
        }, f)

    # Build shell command: run orchestrator, capture exit code, write sentinel
    shell_cmd = f'{cmd_str} 2>&1 | tee {shlex.quote(log_path)}; echo "__ORCH_DONE__:${{PIPESTATUS[0]}}" >> {shlex.quote(log_path)}'

    # Launch in tmux (detached)
    subprocess.run(
        ["tmux", "new-session", "-d", "-s", session, "bash", "-c", shell_cmd],
        capture_output=True
    )

    return jsonify({"ok": True, "job_id": job_id})

# ─── Job API routes ───────────────────────────────────────────────────────────

@app.route("/api/jobs")
def api_jobs():
    return jsonify(get_all_jobs())

@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    job = get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    # Reconcile status
    if job.get("status") == "running" and not is_job_running(job_id):
        job["status"] = "error"
        update_job_status(job_id, "error")
    return jsonify(job)

@app.route("/api/jobs/<job_id>/stream")
def api_job_stream(job_id):
    job = get_job(job_id)
    if not job:
        def error_gen():
            yield sse("ERROR: Job not found")
            yield sse("__DONE__")
        return Response(stream_with_context(error_gen()),
                        mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    log_path = job["log"]
    session = tmux_session_name(job_id)

    def generate():
        yield sse(f"Job: {job_id}  |  Project: {job.get('project', '?')}  |  {job.get('source_summary', '')}")
        yield sse(f"tmux session: {session}  (SSH in and run: tmux attach -t {session})")
        yield sse("─" * 60)
        for line in stream_log(log_path, job_id):
            if line.startswith("EXIT:"):
                code = exit_code(line)
                yield sse("─" * 60)
                yield sse(f"Process exited with code {code}")
            else:
                yield sse(line)
        yield sse("__DONE__")

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/jobs/<job_id>/stop", methods=["POST"])
def api_job_stop(job_id):
    if not is_job_running(job_id):
        return jsonify({"ok": False, "error": "Job is not running"})

    # Kill the tmux session
    subprocess.run(["tmux", "kill-session", "-t", tmux_session_name(job_id)], capture_output=True)

    # Append sentinel to log so streaming clients finish cleanly
    job = get_job(job_id)
    if job and job.get("log"):
        try:
            with open(job["log"], "a") as f:
                f.write("__ORCH_DONE__:130\n")
        except IOError:
            pass

    update_job_status(job_id, "error")
    return jsonify({"ok": True})

# ─── Create / Clone routes ────────────────────────────────────────────────────

@app.route("/create", methods=["POST"])
def create():
    name    = request.form.get("name", "").strip()
    account = request.form.get("account", "personal")

    def generate():
        if not name:
            yield sse("ERROR: Project name required")
            yield sse("__DONE__")
            return

        project_dir = os.path.join(PROJECTS_BASE, account, name)
        gh_creds    = os.path.expanduser(f"~/.config/gh-{account}")

        yield sse(f"Creating project '{name}' ({account})...")
        yield sse("─" * 60)

        # Create directory
        os.makedirs(project_dir, exist_ok=True)
        yield sse(f"✓ Created {project_dir}")

        # git init
        for line in stream_proc(["git", "init", "-b", "main"], cwd=project_dir):
            if line.startswith("EXIT:"):
                if exit_code(line) != "0":
                    yield sse("ERROR: git init failed"); yield sse("__DONE__"); return
            else:
                yield sse(line)

        # Configure git user (required for commit)
        subprocess.run(["git", "config", "user.name", "AI Orchestrator"], cwd=project_dir)
        subprocess.run(["git", "config", "user.email", "orchestrator@ai-server.local"], cwd=project_dir)

        # Create README + initial commit
        with open(os.path.join(project_dir, "README.md"), "w") as f:
            f.write(f"# {name}\n")
        for cmd in [["git", "add", "."], ["git", "commit", "-m", "init"]]:
            for line in stream_proc(cmd, cwd=project_dir):
                if not line.startswith("EXIT:"):
                    yield sse(line)

        # Create GitHub repo (private) and set remote
        yield sse(f"Creating GitHub repo '{name}' (private)...")
        user_result = subprocess.run(
            ["docker", "run", "--rm",
             "-v", f"{gh_creds}:/root/.config/gh:ro",
             "claude-base", "gh", "api", "user", "--jq", ".login"],
            capture_output=True, text=True
        )
        gh_user = user_result.stdout.strip()

        create_cmd = [
            "docker", "run", "--rm",
            "-v", f"{gh_creds}:/root/.config/gh:ro",
            "claude-base",
            "gh", "repo", "create", name, "--private", "--confirm"
        ]
        for line in stream_proc(create_cmd):
            if line.startswith("EXIT:"):
                if exit_code(line) != "0":
                    yield sse("WARNING: gh repo create failed — repo may already exist or gh auth needed")
            else:
                yield sse(line)

        if gh_user:
            remote_url = f"https://github.com/{gh_user}/{name}.git"
            for line in stream_proc(["git", "remote", "add", "origin", remote_url], cwd=project_dir):
                if not line.startswith("EXIT:"):
                    yield sse(line)
            for line in stream_proc(["git", "push", "-u", "origin", "main"], cwd=project_dir):
                if not line.startswith("EXIT:"):
                    yield sse(line)
            yield sse(f"✓ Remote: {remote_url}")

        yield sse("─" * 60)
        yield sse(f"✓ Done — project ready at {project_dir}")
        yield sse("__DONE__")

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/clone", methods=["POST"])
def clone():
    account = request.form.get("account", "personal")
    repo    = request.form.get("repo", "").strip()

    def generate():
        if not repo:
            yield sse("ERROR: No repo selected"); yield sse("__DONE__"); return

        name        = repo.split("/")[-1]
        project_dir = os.path.join(PROJECTS_BASE, account, name)
        os.makedirs(os.path.join(PROJECTS_BASE, account), exist_ok=True)

        yield sse(f"Cloning '{repo}'...")
        yield sse("─" * 60)

        if os.path.isdir(project_dir) and os.listdir(project_dir):
            yield sse(f"WARNING: {project_dir} already exists and is not empty — skipping clone")
            yield sse("─" * 60)
            yield sse(f"✓ Using existing directory at {project_dir}")
            yield sse("__DONE__")
            return

        if account == "personal":
            gh_creds = os.path.expanduser("~/.config/gh-personal")
            projects_dir = os.path.join(PROJECTS_BASE, account)
            cmd = [
                "docker", "run", "--rm",
                "-v", f"{gh_creds}:/root/.config/gh:ro",
                "-v", f"{projects_dir}:/workspace",
                "claude-base",
                "gh", "repo", "clone", repo, f"/workspace/{name}"
            ]
            scrub = None
        else:
            username, password = parse_git_credentials("work")
            if not username or not password:
                yield sse("ERROR: Could not read Bitbucket credentials")
                yield sse("__DONE__"); return
            clone_url = f"https://{username}:{password}@bitbucket.org/{repo}.git"
            cmd = ["git", "clone", clone_url, project_dir]
            scrub = password

        for line in stream_proc(cmd, scrub=scrub):
            if line.startswith("EXIT:"):
                code = exit_code(line)
                yield sse("─" * 60)
                yield sse(f"✓ Cloned to {project_dir}" if code == "0" else f"ERROR: Clone failed (exit {code})")
            else:
                yield sse(line)

        yield sse("__DONE__")

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7842, debug=False)
```

</details>

### index.html (New Job page)

See the full file at `~/orchestrator/ui/templates/index.html`. This is the job creation page — a centered form card for configuring and launching orchestrator runs. On submit, it POSTs to `/run`, receives a job ID, and redirects to `/jobs#{job_id}`.

### jobs.html (Jobs monitoring page)

See the full file at `~/orchestrator/ui/templates/jobs.html`. This is the job monitoring page with two views:
- **Job list** — cards showing project name, source summary, status badge (RUNNING/DONE/ERROR), and relative timestamps. Auto-refreshes every 5 seconds.
- **Job detail** — click a job to view its full console output streamed via SSE. Includes stop button for running jobs, copy button, and verbose toggle.

---

## 13. Project Configuration & CLAUDE.md

Each project needs a `CLAUDE.md` at its root. This file gives Claude context about the project and tells it how to behave when invoked by the orchestrator during planning, review, and commit phases.

A complete template is provided below. Copy it into your project and fill in the project-specific sections:

```bash
nano ~/projects/personal/my-project/CLAUDE.md
```

#### `CLAUDE.md` template

````markdown
# Project: [Your Project Name]

## Overview
[Brief description of what this project does and its purpose]

## Tech Stack
- **Language:** [e.g. Python 3.11, TypeScript 5]
- **Framework:** [e.g. FastAPI, Next.js]
- **Database:** [e.g. PostgreSQL via SQLAlchemy]
- **Key dependencies:** [list 3–5 most important ones]

## Architecture
[How the codebase is organised — describe the main directories and what lives in each]

```
src/
├── [module]/    ← [what it does]
├── [module]/    ← [what it does]
└── [module]/    ← [what it does]
```

## Coding Conventions
- **Naming:** [e.g. snake_case for Python, camelCase for JS variables]
- **Error handling:** [e.g. raise AppError subclasses, never bare except]
- **Imports:** [e.g. absolute imports only, grouped: stdlib / third-party / local]
- **Types:** [e.g. type annotations required on all functions]
- **Tests:** [e.g. pytest, one test file per module, fixtures in conftest.py]

## Build & Test Commands
```bash
# Install dependencies
[command]

# Run tests
[command]

# Lint
[command]

# Build / start dev server
[command]
```

---

## Orchestrator Instructions

This project uses `orchestrator.py` for AI-assisted development. When Claude is
invoked by the orchestrator, the following rules apply.

### Planning Phase

When asked to produce a plan, respond with ONLY a JSON object (no prose).
Use this structure:

```json
{
  "branch_name": "feature/short-description",
  "subtasks": [
    {
      "id": 1,
      "description": "Clear, specific description of what to implement",
      "files_to_write": ["relative/path/to/file.py"],
      "files_to_read": ["relative/path/to/context.py"],
      "complexity": "standard"
    }
  ],
  "self_tasks": [
    "Description of task Claude must handle directly (complex logic, integration, etc.)"
  ]
}
```

Complexity levels:
- `simple` — boilerplate, data models, type definitions, config files
- `standard` — typical feature implementation, CRUD, tests
- `complex` — architecture decisions, cross-cutting concerns, security-sensitive code

Partitioning rules:
- No two subtasks may write to the same file
- files_to_write must use full relative paths from project root (e.g. "src/middleware/auth.py")
- Assign files_to_read generously — agents do better with more context
- Self_tasks are for anything requiring judgement, cross-module integration,
  or that cannot be isolated to specific files

### Review Phase

When asked to review agent output:
1. Read the diff and every changed file
2. Fix bugs, inconsistencies, and style violations
3. Implement any failed or reserved tasks
4. Run tests — fix failures before proceeding
5. Do not commit during review

### Commit Phase

When asked to commit:
1. `git add -A`
2. Commit with format: `<type>: <description>` (feat/fix/refactor/test/docs/chore)
3. `git push -u origin <branch>`
4. `gh pr create` with a clear title and body

---

## Local LLM Agent Context

When delegating to local LLM agents, prompts should include:
- The relevant section of this CLAUDE.md (conventions + patterns)
- The full content of each file in files_to_read
- The exact function signatures and return types expected
- One example of similar existing code from the project

Keep agent tasks small and specific — one function or one component at a time
performs significantly better than asking for an entire module.
````

### What to Include

The CLAUDE.md needs four things to work well with the orchestrator:

**1. Project overview** — what the project does, its tech stack, and how the codebase is organised. Claude reads this during planning to make sensible subtask assignments and during review to understand expected patterns.

**2. Coding conventions** — naming, error handling, import style, test structure. This is what keeps agent-generated code consistent with your existing code.

**3. Build and test commands** — Claude runs these during review to verify the implementation works before committing.

**4. Orchestrator instructions** — the template includes a pre-filled section that tells Claude exactly how to respond during the planning phase (JSON format, partitioning rules) and what to do during review and commit. Keep this section intact.

### Subdirectory CLAUDE.md Files

For larger projects, you can add `CLAUDE.md` files to specific subdirectories. These are automatically picked up by Claude Code and give agents more targeted context when they're working in that part of the codebase:

```
my-project/
├── CLAUDE.md              ← project-wide conventions and orchestrator instructions
├── src/
│   ├── api/
│   │   └── CLAUDE.md      ← API route patterns, response format, auth rules
│   └── models/
│       └── CLAUDE.md      ← ORM patterns, migration conventions
└── tests/
    └── CLAUDE.md          ← test structure, fixtures, coverage expectations
```

Keep subdirectory CLAUDE.md files short and pattern-focused — they're most useful for telling agents what conventions apply in that directory.

---

## 14. Running Projects in Containers

**This section is optional.** The orchestrator (Section 10) handles most workflows automatically — you give it a task, it plans, executes, commits, and creates a PR. You don't need containers for that.

**Use containers only when you want manual interactive sessions** — for example, when you want to:
- Work directly with Claude Code in a chat-style session
- Debug something hands-on before automating it
- Explore a new codebase interactively

If you're happy with the orchestrator workflow, you can skip this section entirely and come back to it later if needed.

### When to Use Each Approach

**Orchestrator (automated):**
```bash
orch --source prompt:"add rate limiting" --project-dir ~/projects/work/api
```
Claude plans the work, spawns agents, they execute in parallel, commits are made, PR is created. You review the diff and merge.

**Container (manual):**
```bash
~/new-project.sh  # launches container
# Inside: tmux + claude (interactive chat)
```
You work directly with Claude Code in a conversation. Useful for exploration, debugging, or when you want full control.

---

### Project Directory Structure

```bash
mkdir -p ~/projects/personal
mkdir -p ~/projects/work
```

### Helper Script — New Project Launcher

```bash
nano ~/new-project.sh
chmod +x ~/new-project.sh
```

```bash
#!/bin/bash

echo "Project name:"
read PROJECT_NAME

echo "Account (personal/work):"
read ACCOUNT

if [ "$ACCOUNT" = "personal" ]; then
    CLAUDE_CREDS=~/.claude-personal
    GH_CREDS=~/.config/gh-personal
    DIR=~/projects/personal/$PROJECT_NAME
elif [ "$ACCOUNT" = "work" ]; then
    CLAUDE_CREDS=~/.claude-work
    GH_CREDS=~/.config/gh-work
    DIR=~/projects/work/$PROJECT_NAME
else
    echo "Invalid account. Use 'personal' or 'work'."
    exit 1
fi

mkdir -p "$DIR"

echo "Starting container '$PROJECT_NAME' with $ACCOUNT account..."
echo "Ollama is available at http://host.docker.internal:11434"

docker run -it \
    --name "$PROJECT_NAME" \
    --add-host=host.docker.internal:host-gateway \
    --memory=4g \
    -v "$DIR":/workspace \
    -v "$CLAUDE_CREDS":/root/.claude:ro \
    -v "$GH_CREDS":/root/.config/gh:ro \
    claude-base \
    bash -c "[ \"$ACCOUNT\" = \"work\" ] && ln -sf /root/.config/gh/.gitconfig /root/.gitconfig; exec bash"
```

### Launch and Run

```bash
~/new-project.sh
```

Enter project name and account when prompted. Inside the container, initialise git:

```bash
git init && git add -A && git commit -m "init"
```

Start Claude Code inside tmux. Tmux is a terminal multiplexer — it keeps your session running even if your SSH connection drops. This is essential for WiFi stability:

```bash
tmux new -s claude
claude --dangerously-skip-permissions
```

**Why tmux?** Claude Code sessions can run for minutes or hours. If your SSH connection drops mid-session, Claude Code would crash and you'd lose all progress. Tmux keeps the session alive on the server. If you disconnect, just reconnect via SSH and run:

```bash
docker exec -it project-name bash
tmux attach -t claude
```

You'll be back exactly where you left off.

**Note on `--dangerously-skip-permissions`:** This flag disables Claude Code's confirmation prompts, allowing it to take filesystem and shell actions autonomously. It is safe to use here *specifically because* the Docker container provides isolation — Claude Code can only affect files inside the container's `/workspace`, which is your project directory. Do not use this flag outside of a container on your host system.

### Managing Containers

```bash
# List running containers
docker ps

# Reattach to a container
docker exec -it project-name bash

# Stop / start
docker stop project-name
docker start -i project-name

# Remove (project files persist on host)
docker rm project-name
```

---

## 15. VS Code & Cursor Remote Access

If you use VS Code or Cursor, you can open projects directly on the server with full editor support — your extensions, themes, keybindings, and git integration all work as if the project were local.

### Install the Remote - SSH Extension

In VS Code or Cursor, install the **Remote - SSH** extension:
- VS Code: search "Remote - SSH" in the Extensions panel (publisher: Microsoft)
- Cursor: same extension, same process — Cursor is VS Code-based and supports it natively

### Connect to the Server

1. Press `Ctrl+Shift+P` (or `Cmd+Shift+P` on Mac) → type **"Remote-SSH: Connect to Host"**
2. Enter: `your-username@ai-server.local`
3. The editor installs its server component on the Pi automatically (one-time, takes ~30 seconds)
4. Once connected, use **File → Open Folder** and navigate to `~/projects/` to open any project

The editor title bar shows `SSH: ai-server` to confirm you're working remotely.

### Over Tailscale (from anywhere)

Once Tailscale is set up (Section 16), connect using the Tailscale IP instead:

```
your-username@100.x.x.x
```

This works from any network — office, coffee shop, phone hotspot.

### SSH Config (Optional — saves typing)

Add an entry to `~/.ssh/config` on your laptop so you can connect by name:

```
Host ai-server
    HostName ai-server.local
    User your-username
    IdentityFile ~/.ssh/id_ed25519
```

**Important:** The `IdentityFile` path must be absolute (starting with `~/` or a full path like `C:\Users\...` on Windows). Relative paths like `.ssh/id_ed25519` will fail with "no such identity" errors when VS Code/Cursor tries to connect.

Then connect with just `ai-server` — or click it in the Remote-SSH "saved hosts" list.

### Comparison: VS Code/Cursor Remote-SSH vs code-server

| | VS Code / Cursor Remote-SSH | code-server |
|---|---|---|
| **Editor** | Your full local editor | Browser-based VS Code |
| **Extensions** | All your existing extensions | Install separately per-server |
| **Access** | Requires VS Code/Cursor installed | Any browser (phone, tablet, etc.) |
| **Setup** | One extension install | Service running on server |
| **Best for** | Primary development machine | Quick access, phones, shared machines |

Both are worth having. Use Remote-SSH for serious work from your main laptop, and code-server as a fallback from other devices.

---

## 16. Install code-server (Browser Access)

Access your server from any device with a browser — laptop, phone, tablet, Pi desktop.

```bash
curl -fsSL https://code-server.dev/install.sh | sh
```

Create the config file:

```bash
mkdir -p ~/.config/code-server
nano ~/.config/code-server/config.yaml
```

```yaml
bind-addr: 0.0.0.0:8080
auth: password
password: your-strong-password-here
cert: false
```

**Config explained:**
- `bind-addr: 0.0.0.0:8080` — listens on all network interfaces on port 8080, so you can reach it from other devices on your network
- `auth: password` — the *type* of authentication to use. `password` means require a password to access the UI. The only other option is `none` (no authentication), which is only safe behind a firewall or VPN
- `password` — the *actual password value* used when `auth: password` is set. Set this to any strong password you choose — it's what you'll type in your browser when you open code-server. There's no username, just the password.
- `cert: false` — disables HTTPS. Fine when accessing via Tailscale (which encrypts traffic), but see the security note below

Enable and start code-server:

```bash
sudo systemctl enable --now code-server@$USER
```

Access at `http://ai-server.local:8080` from any device on your network. You'll be prompted for the password you set above.

**Security note:** code-server runs over plain HTTP (unencrypted). This is fine when accessing via Tailscale, which encrypts all traffic in transit. Do not access code-server over your local LAN from untrusted networks, as credentials and code would be transmitted in cleartext. If you need TLS on the local network, set `cert: true` in the config to enable a self-signed certificate.

From code-server's terminal, you can:
- Run `~/new-project.sh` to start new projects
- Run `orch` to launch orchestrated workflows
- `docker exec` into running containers
- Browse and edit project files in `~/projects/`
- Monitor container output

### Optional: Portainer (Visual Container Management)

Especially useful for monitoring from your phone:

```bash
docker volume create portainer_data

docker run -d \
  -p 9443:9443 \
  --name portainer \
  --restart=always \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v portainer_data:/data \
  portainer/portainer-ce:2.21.5
# Check https://github.com/portainer/portainer/releases for the latest stable version
```

Access at `https://ai-server.local:9443`.

---

## 17. Install Tailscale (Remote Access)

Secure access from anywhere without exposing ports to the internet.

### On the Server

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Follow the auth URL. Optionally enable Tailscale SSH:

```bash
sudo tailscale up --ssh
```

### On Your Other Devices

Install the Tailscale app on every device you want to access the server from (laptops, phones, tablets). Sign into the same Tailscale account.

### Access

- **code-server:** `http://100.x.x.x:8080`
- **Portainer:** `https://100.x.x.x:9443`
- **SSH:** `ssh your-username@100.x.x.x`
- **VS Code / Cursor Remote-SSH:** connect to `your-username@100.x.x.x`

Works from anywhere — home, office, coffee shop, your phone on the bus.

---

## 18. Multi-Repo Project Setup

For projects spanning multiple repositories, use the **manual container workflow** (the orchestrator currently supports single-repo projects only).

### Mount Both Repos

```bash
docker run -it \
    --name work-feature-xyz \
    --add-host=host.docker.internal:host-gateway \
    --memory=4g \
    -v ~/projects/work/repo-a:/workspace/repo-a \
    -v ~/projects/work/repo-b:/workspace/repo-b \
    -v ~/.claude-work:/root/.claude:ro \
    -v ~/.config/gh-work:/root/.config/gh:ro \
    claude-base \
    bash
```

### Workspace-Level CLAUDE.md

Create `/workspace/CLAUDE.md` that describes the relationship:

```markdown
# Multi-Repo Workspace

## Repositories
- **repo-a** (Backend API): /workspace/repo-a
- **repo-b** (Frontend): /workspace/repo-b

## How They Relate
- repo-b calls repo-a's REST API
- Shared types are defined in repo-a/src/types and must be kept in sync
  with repo-b/src/api/types
- Changes to API endpoints in repo-a require corresponding updates in
  repo-b's API client

## Cross-Repo Rules
- When modifying an API endpoint, always update both repos
- Run tests in both repos before committing
- Create separate commits per repo but a single PR description
  covering both sets of changes

## When delegating to the local LLM:
- Always include the relevant type definitions from both repos in the prompt
- Specify which repo the generated code belongs to
```

### Per-Repo CLAUDE.md

Each repo also has its own `CLAUDE.md` with repo-specific conventions:

```
/workspace/
├── CLAUDE.md              ← cross-repo context
├── repo-a/
│   ├── CLAUDE.md          ← backend conventions
│   └── ...
└── repo-b/
    ├── CLAUDE.md          ← frontend conventions
    └── ...
```

---

## 19. Upgrading to Mac Mini

When you're ready to upgrade from the Pi 5:

### 1. Set Up the Mac Mini

Install Homebrew, then:

Docker (OrbStack is lighter than Docker Desktop on macOS):

```bash
brew install orbstack
```

Ollama:

```bash
brew install ollama
ollama serve
```

Pull models — more RAM means bigger models:

```bash
ollama pull deepseek-coder-v2:16b
# On 24GB Mac Mini:
ollama pull deepseek-coder:33b-instruct-q4_0
```

Node.js and Claude Code:

```bash
brew install node
npm install -g @anthropic-ai/claude-code
```

code-server, Tailscale, GitHub CLI:

```bash
brew install code-server
brew install --cask tailscale
brew install gh
```

### 2. Migrate Projects

Pull projects from the Pi:

```bash
rsync -av your-username@ai-server.local:~/projects/ ~/projects/
```

Copy the orchestrator:

```bash
rsync -av your-username@ai-server.local:~/orchestrator/ ~/orchestrator/
```

Recreate the venv on the Mac:

```bash
python3 -m venv ~/orchestrator/.venv
~/orchestrator/.venv/bin/pip install httpx
```

### 3. Re-authenticate on the Mac Mini

Since credentials are stored on the host (not in images), you just need to re-authenticate once on the new machine:

```bash
mkdir -p ~/.claude-personal ~/.config/gh-personal
mkdir -p ~/.claude-work ~/.config/gh-work
```

Personal — run `claude` inside the container to authenticate, then `/quit` to exit, then `gh auth login`:

```bash
docker run -it --rm \
    -v ~/.claude-personal:/root/.claude \
    -v ~/.config/gh-personal:/root/.config/gh \
    claude-base bash
```

Work — run `claude` to authenticate, then `/quit`, then set up git credentials:

```bash
docker run -it --rm \
    -v ~/.claude-work:/root/.claude \
    -v ~/.config/gh-work:/root/.config/gh \
    claude-base bash
```

### 4. Update Orchestrator Defaults

On the Mac Mini you can use larger models and more parallel agents. Update your alias or the script defaults:

```bash
# Update the default model and agents in orchestrator.py, or override via CLI:
orch --source prompt:"your task" \
     --project-dir ~/projects/work/api \
     --model deepseek-coder-v2:16b \
     --agents 4
```

### 5. Repurpose the Pi 5

Options:
- Keep it as a secondary/backup server
- Dedicate it to Home Assistant
- Use it as a network monitor
- Use it as a desktop with a wireless keyboard and monitor

---

## 20. Maintenance & Backups

### System Updates

OS (unattended-upgrades handles security patches automatically, but run full upgrades periodically):

```bash
sudo apt update && sudo apt full-upgrade -y
```

Ollama models:

```bash
ollama pull deepseek-coder:6.7b
```

Claude Code:

```bash
npm update -g @anthropic-ai/claude-code
```

Orchestrator dependencies:

```bash
~/orchestrator/.venv/bin/pip install --upgrade httpx
```

Rebuild the base Docker image periodically to pick up Node/npm updates:

```bash
cd ~/docker/claude-base
docker build --no-cache -t claude-base .
```

### Re-authenticate Claude (When Tokens Expire)

Since credentials are mounted from the host (not baked into images), re-authentication updates the host directory:

Personal:

```bash
docker run -it --rm \
    -v ~/.claude-personal:/root/.claude \
    claude-base bash -c "claude"
```

Work:

```bash
docker run -it --rm \
    -v ~/.claude-work:/root/.claude \
    claude-base bash -c "claude"
```

Inside each container, run `claude`, complete the auth flow, then exit with `/quit` to return to the shell, then `exit` to leave the container.

**Note on running containers:** Containers mount credentials as read-only (`:ro`). Whether they pick up refreshed tokens without a restart depends on how Claude Code caches its auth internally. If a container still shows auth errors after re-authenticating, stop and recreate it.

### Backup Project Files

To an external drive:

```bash
rsync -av ~/projects/ /mnt/backup/projects/
```

To cloud storage using rclone — install and configure once:

```bash
sudo apt install rclone -y
rclone config
```

Then sync:

```bash
rclone sync ~/projects/ remote:ai-server-backup/projects/
```

### Docker Cleanup

```bash
# Check disk usage
docker system df

# Remove stopped containers
docker container prune

# Remove unused images
docker image prune -a

# Remove everything unused
docker system prune -a --volumes
```

### Monitor Server Health

```bash
# Disk space
df -h

# Memory (important — Ollama + Docker containers share 16GB)
free -h

# Running containers
docker ps

# Ollama status
systemctl status ollama
curl http://localhost:11434/api/tags
```

---

## 21. Troubleshooting

### Orchestrator: Claude CLI Flags Don't Work
- Symptom: `claude` errors out or doesn't behave non-interactively
- Fix: Run `claude --help` and check the correct flags for non-interactive/print mode. Update the constants at the top of `orchestrator.py`: `CLAUDE_CMD`, `CLAUDE_FLAGS`, and `CLAUDE_PROMPT_FLAG`
- This is the most likely first-run issue — CLI interfaces change between versions

### Orchestrator: Account Switching Doesn't Work
- Symptom: Both accounts route to the same Claude session
- Cause: `CLAUDE_CONFIG_DIR` is not respected by your version of Claude Code
- Fix: Uncomment the `HOME`-override fallback block in the `_build_env()` function of `orchestrator.py` and comment out the `CLAUDE_CONFIG_DIR` lines. See the inline comments in the script. Remember to also uncomment the `import tempfile`, `import shutil`, and `import atexit` lines.

### Orchestrator: Claude Returns No Plan / Unparseable JSON
- Claude Code sometimes adds prose before or after the JSON. The orchestrator tries to extract JSON from anywhere in the response, but very long preambles can confuse it.
- Fix: Improve your CLAUDE.md — make sure the orchestrator instructions section explicitly says "respond with ONLY a JSON object."
- Debug: Add `print(plan_output)` temporarily before the `parse_plan()` call to see what Claude actually returned.

### Orchestrator: Agent Timeout
- Symptom: `Agent N timed out after 180s`
- Cause: Model too large for the hardware, or Ollama is memory-constrained
- Fix: Reduce `--agents` count (fewer parallel agents = more RAM per model), use a smaller model, or increase `AGENT_TIMEOUT` in the script
- Check: `free -h` while the orchestrator runs to see if RAM is being exhausted

### Orchestrator: "Model not found"
- The orchestrator checks that the model exists before running agents
- Fix: `ollama pull <model-name>` to install the model
- Run `ollama list` to see what's available

### Orchestrator: "Working tree has uncommitted changes"
- The orchestrator checks for a clean git state before creating a branch
- Fix: `git stash` or `git commit` your pending changes, then re-run

### Orchestrator: GitHub Issue Fetch Fails
- Ensure `gh auth status` shows you're authenticated for the correct account (run this inside a container, not on the host — `gh` is not installed on the host)
- Ensure `--project-dir` points to a directory that is a cloned GitHub repo (has a `.git` directory with a remote pointing to GitHub)
- If the repo isn't cloned yet, pass `--repo owner/repo-name` — the orchestrator will clone it automatically before fetching issues
- The "in-progress" label is created automatically if it doesn't exist

### Orchestrator: Agents Write to Wrong Files
- The orchestrator enforces file assignments by exact path match
- Fix: Make `files_to_write` paths in the plan very specific. The CLAUDE.md template already instructs Claude to use full relative paths.
- Agent output uses `[FILE: path]` markers. If agents don't produce these markers, the fallback parser tries to match filenames but may fail on ambiguous output.

### Ollama Is Slow on Pi 5
This is expected. 7B models run at ~2-5 tokens/sec on ARM CPU. Mitigation:
- Use the smallest effective model (deepseek-coder:6.7b over larger options)
- Keep `--agents` at 1 or 2 so each agent has more RAM
- Upgrade to Mac Mini for 10-15x speed improvement

### Container Can't Reach Ollama
- Verify `--add-host=host.docker.internal:host-gateway` is in your `docker run` command
- Check Ollama is listening on all interfaces: `curl http://0.0.0.0:11434/api/tags`
- Verify Ollama service is running: `systemctl status ollama`
- Check firewall: `sudo ufw status` — Docker bridge subnet must be allowed on port 11434

### Claude Code Auth Expired
- See re-authentication steps in Maintenance section
- Symptom: auth errors when Claude Code tries to run (orchestrator or container)
- The orchestrator will surface the auth error in its output
- If a running container still has issues after re-auth, recreate it

### Out of Memory
- Check what's using RAM: `free -h` and `docker stats`
- Ollama loads models into RAM on demand. If a model + Docker containers exceed 16GB, Ollama will be killed by the OOM killer
- Solution: stop unused containers, reduce `--agents`, or use a smaller model
- On Mac Mini: less of an issue with 24GB

### NVMe Not Detected
- Check M.2 HAT+ connection and SSD form factor compatibility (2230/2242)
- Run `lsblk` and `dmesg | grep nvme`

### code-server Not Loading
- Check it's running: `sudo systemctl status code-server@$USER`
- Check firewall: `sudo ufw status` — port 8080 must be open
- Try direct IP: `http://[pi-ip-address]:8080`

### WiFi Drops / Sessions Lost
- Use tmux inside every container — sessions survive disconnects
- Assign a static IP via router DHCP reservation
- Consider a powerline Ethernet adapter for stability

### Docker Eating Disk Space
```bash
docker system df          # see usage
docker system prune -a    # clean everything unused
```

---

## Quick Reference

| Task | Command |
|------|---------|
| SSH into server | `ssh user@ai-server.local` |
| Run orchestrator | `orch --source prompt:"task" --project-dir ~/projects/...` |
| Dry run (plan only) | `orch --source prompt:"task" --project-dir ... --dry-run` |
| From GitHub issue | `orch --source github --project-dir ... --account work` |
| Web UI — New Job | `http://ai-server.local:7842` |
| Web UI — Jobs | `http://ai-server.local:7842/jobs` |
| Reattach to running job | `tmux attach -t orch-JOBID` |
| List running jobs | `tmux ls` |
| New container project | `~/new-project.sh` |
| List containers | `docker ps -a` |
| Enter container | `docker exec -it name bash` |
| Start Claude Code | `tmux new -s claude` → `claude --dangerously-skip-permissions` |
| Reattach tmux (container) | `tmux attach -t claude` |
| Check Ollama models | `ollama list` |
| Pull new model | `ollama pull model-name` |
| Test Ollama API | `curl http://localhost:11434/api/tags` |
| code-server | `http://ai-server.local:8080` |
| Portainer | `https://ai-server.local:9443` |
| Server health | `free -h` / `df -h` / `docker stats` |

---

## Workflow Cheat Sheet

### Web UI workflow (recommended — survives disconnects)
```
1.  Open http://ai-server.local:7842 from any device
2.  Fill in the form: source, project, account, model
3.  Click Run Orchestrator — redirects to Jobs page
4.  Start more jobs if you want — they run concurrently
5.  Close your laptop — all jobs keep going in their own tmux sessions
6.  Reopen the browser, go to /jobs — click any job to see live output
7.  You review the PRs on GitHub
```

### CLI workflow (via SSH)
```
1.  SSH or open code-server from any device
2.  cd ~/projects/personal/my-project  (or work/)
3.  orch --source prompt:"what you need" --account personal
      (or --source github / --source file:task.md)
4.  Orchestrator runs: plan → branch → agents → Claude review → PR
5.  You review the PR on GitHub
```

### Manual Claude Code workflow (for interactive sessions or multi-repo)
```
1.  ~/new-project.sh → name it, pick account
2.  Inside container:
      git init && git add -A && git commit -m "init"
      tmux new -s claude
      claude --dangerously-skip-permissions  # safe inside container
3.  Describe your task to Claude Code interactively
4.  Ctrl+B then D to detach tmux (container keeps running)
5.  Reconnect anytime: docker exec -it project-name bash → tmux attach -t claude
```

---

*Last updated: February 2026. Verify current installation instructions for all tools before following this guide.*
