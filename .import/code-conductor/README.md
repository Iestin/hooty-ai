# Code Conductor

An AI-powered development pipeline that turns a task description into a reviewed, committed pull request — automatically. Claude Code acts as the senior engineer (planning, reviewing, committing), while local LLMs run in parallel as draft workers. You stay in the decision seat and approve the final PR.

Runs on a Linux server, Mac, or Windows (WSL2). Controlled via a browser UI or CLI.

---

## What it does

You give Code Conductor a task — a prompt, a markdown file, or a GitHub issue. It then:

1. **Plans** — Claude Code reads your project's `CLAUDE.md` and produces a partitioned subtask plan, assigning non-overlapping files to each subtask
2. **Branches** — creates a git feature branch
3. **Drafts** — runs local LLM agents in parallel (one per subtask), each writing to its assigned files
4. **Reviews** — Claude Code reads all diffs, fixes issues, implements anything the local models couldn't handle, and runs your test suite
5. **Ships** — commits, pushes, and opens a pull request for your review

The pipeline is deterministic. Claude and the local LLMs are workers — `orchestrator.py` controls what happens and when. Nothing is improvised.

---

## How it works

```
You (browser or CLI)
    │
    ▼
orchestrator.py  ─── reads task from: prompt / .md file / GitHub issue
    │
    ├── 1. Claude Code        → structured JSON plan (branch + subtasks)
    ├── 2. git checkout -b    → feature branch
    ├── 3. Ollama agents (×N) → parallel file drafts (one agent per subtask)
    ├── 4. Claude Code        → review diffs, fix, test
    └── 5. Claude Code        → commit + git push + gh pr create
```

**Why local LLMs?** They handle the easy 80% — boilerplate, CRUD, tests, documentation — in parallel and for free, without touching your Claude API limits. Claude handles the hard 20%: architecture decisions, cross-module integration, review.

**Why Claude Code (not the API)?** The CLI subprocess interface uses your existing Anthropic subscription — no per-token billing on top.

---

## Tech stack

| Tool | Purpose | Where it runs |
|---|---|---|
| `orchestrator.py` | Pipeline controller — orchestrates all phases | Host |
| Flask | Web UI backend (job submission + log streaming) | Host |
| [Claude Code](https://www.anthropic.com/claude-code) | Senior AI engineer — planning, review, commits | Host → Anthropic cloud |
| [Ollama](https://ollama.com) | Local LLM runner for parallel draft agents | Host |
| Docker | Isolated containers for project agent runs | Host |
| [GitHub CLI (`gh`)](https://cli.github.com) | PR creation, issue management | Docker containers |
| tmux | Persistent sessions — jobs survive browser disconnects | Host |
| [httpx](https://www.python-httpx.org) | Async HTTP client for Ollama API | Python venv |
| Python 3.11+ | Runtime for `orchestrator.py` and the web UI | Host venv |
| Node.js 22 | Required runtime for Claude Code | Host |
| Git | Branch management, commits, PRs | Host + containers |

### Ollama endpoint

By default, Code Conductor connects to Ollama at `http://localhost:11434`. To change this (e.g. to use a remote Ollama instance or route through [Hooty AI](#using-with-hooty-ai)), set the `OLLAMA_BASE` environment variable:

```bash
export OLLAMA_BASE=http://localhost:7840
```

This is used by both `orchestrator.py` (CLI) and the web UI. When running as a service, the environment variable is set in the LaunchAgent plist (macOS) or systemd unit (Linux) — the installer configures this automatically if `OLLAMA_BASE` is set when you run the installer.

---

## Quickstart

**Linux / WSL2:**
```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install.sh | bash
```

**macOS** (requires [Homebrew](https://brew.sh) and [Docker Desktop](https://www.docker.com/products/docker-desktop/) first):
```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install-mac.sh | bash
```

Both scripts install everything end-to-end and pause twice for interactive authentication (Claude Code and GitHub/GitLab CLI).

---

## Setup

### Prerequisites

Before running the installer, you'll need:

- An [Anthropic account](https://console.anthropic.com) with Claude Code access (subscription or API key)
- A [GitHub personal access token](https://github.com/settings/tokens) with `repo` and `read:org` scopes (for `gh auth login`)
- At least **8 GB RAM** (16 GB recommended for 13B+ local models)
- **20–50 GB free disk** for Docker images and Ollama models

---

### Linux

Run the one-liner and follow the prompts:

```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install.sh | bash
```

**What it installs:**
- System packages: `tmux`, `git`, `curl`, `python3`, `ufw`
- Node.js 22 (via NodeSource)
- Claude Code (`@anthropic-ai/claude-code`)
- Docker (via `get.docker.com`) + adds your user to the `docker` group
- Ollama + sets `OLLAMA_HOST=0.0.0.0` so containers can reach it + pulls `deepseek-coder:6.7b`
- Python venv at `~/code-conductor/.venv` with `httpx` and `flask`
- `code-conductor` command (symlinked to `~/.local/bin`)
- `claude-base` Docker image (used for all agent container runs)
- systemd service (`code-conductor-ui`) so the web UI auto-starts on boot
- UFW firewall rules (SSH + port 7842)

**After install, log out and back in** (required for Docker group membership), then:

```bash
code-conductor      # starts the web UI
```

Open `http://your-server:7842` in your browser.

---

### macOS

**Prerequisites:** [Homebrew](https://brew.sh) and [Docker Desktop](https://www.docker.com/products/docker-desktop/) must be installed and Docker must be running before you start.

```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install-mac.sh | bash
```

**What it installs:**
- CLI tools via Homebrew: `node`, `tmux`, `git`, `gh`, `glab`
- Claude Code (`@anthropic-ai/claude-code`)
- Ollama + pulls `deepseek-coder:6.7b`
- Python venv at `~/code-conductor/.venv` with `httpx` and `flask`
- `code-conductor` command (symlinked to `~/.local/bin`)
- `claude-base` Docker image (used for all agent container runs)
- Optionally: a LaunchAgent so the web UI starts on login

The script pauses twice for interactive authentication (Claude Code and GitHub CLI).

**After install:**

```bash
source ~/.zshrc   # pick up PATH changes in your current shell
code-conductor    # start the web UI
```

Open `http://localhost:7842`. If you skipped the LaunchAgent, run the UI inside tmux so it persists after closing the terminal:

```bash
tmux new -s cc
code-conductor
```

**tmux basics:**

| Action | Keys |
|---|---|
| Detach (leave running in background) | `Ctrl+B` then `D` |
| Kill the session | `Ctrl+B` then `X`, confirm with `Y` |
| Reattach to a session | `tmux attach -t cc` |

#### Mac Mini headless server setup

A Mac Mini makes an excellent always-on Code Conductor server. Here's how to set one up from scratch without an Apple account.

**1. Initial macOS setup — skip Apple ID**

During first boot, the setup wizard will prompt you to sign in with an Apple ID. Click **"Sign In Later"** (or **"Set Up Without Apple ID"**) to create a plain local account instead. The machine runs fine without one — you just won't have App Store or iCloud, which aren't needed here.

If the machine is already set up with an Apple ID and you want to remove it:

**System Settings → [your name] → Sign Out**

Choose to keep a local copy of your data when prompted.

**2. Enable SSH so you can manage it without a monitor**

Go to **System Settings → General → Sharing** and turn on **Remote Login**. This starts the SSH server.

From any other machine on your network:
```bash
ssh yourname@mac-mini.local
```

Replace `yourname` with the macOS username you created during setup. After this you can unplug the monitor — everything else is done over SSH.

**Set up SSH key authentication (recommended)**

Using a key pair is more secure than a password and means you won't be prompted every time you connect.

On your local machine (the one you SSH *from*):

```bash
# Generate a key pair — name it something recognisable
ssh-keygen -t ed25519 -C "mac-mini" -f ~/.ssh/mac_mini
```

This creates `~/.ssh/mac_mini` (private key) and `~/.ssh/mac_mini.pub` (public key). Copy the public key to the Mac Mini:

```bash
ssh-copy-id -i ~/.ssh/mac_mini.pub yourname@mac-mini.local
```

Add an entry to `~/.ssh/config` on your local machine so you don't have to type flags each time:

```
Host mac-mini
    HostName mac-mini.local
    User yourname
    IdentityFile ~/.ssh/mac_mini
```

Now you can connect with just:

```bash
ssh mac-mini
```

Optionally, disable password login on the Mac Mini once key auth is working. Edit `/etc/ssh/sshd_config`:

```
PasswordAuthentication no
ChallengeResponseAuthentication no
```

Then restart SSH:

```bash
sudo launchctl stop com.openssh.sshd
sudo launchctl start com.openssh.sshd
```

**3. Install prerequisites over SSH**

Connect via SSH, then install [Homebrew](https://brew.sh):
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) — this still requires a one-time GUI interaction. Either keep a monitor connected for this step, or use Screen Sharing (enable it in **System Settings → General → Sharing → Screen Sharing**) to complete it remotely.

Once Docker Desktop has been opened at least once and set to start on login, you can manage everything else headlessly over SSH.

**4. Run the Code Conductor installer**

```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install-mac.sh | bash
```

When the installer pauses for authentication, complete the steps in the same SSH session.

**5. Set a friendly local hostname (optional)**

By default your Mac is reachable by its auto-generated name (e.g. `Hootys-Mac-mini.local`). You can give it a shorter name:

```bash
sudo scutil --set ComputerName "ai-server"
sudo scutil --set LocalHostName "ai-server"
sudo scutil --set HostName "ai-server"
```

After that, any device on your network can reach it at `ai-server.local` — for SSH and the web UI:

```bash
ssh yourname@ai-server.local
# http://ai-server.local:7842
```

---

#### Using your Mac as a sandbox server

The web UI binds to `0.0.0.0:7842`, so it's reachable from other devices on your network — no code change needed.

**1. Start the UI in a persistent tmux session:**
```bash
tmux new -s cc
code-conductor
```

**2. Find your Mac's local IP:**
```bash
ipconfig getifaddr en0
```

**3. Allow port 7842 through the macOS firewall** (if enabled):

Go to **System Settings → Network → Firewall → Options** and ensure incoming connections aren't blocked for Python, or turn off the firewall on a trusted local network.

**4. Access from other devices:**

Open `http://<mac-ip>:7842` in any browser on the same network.

---

### Windows

#### Option A — Run Code Conductor locally (WSL2)

WSL2 gives you a full Linux environment on Windows. The Linux install script runs inside it unchanged.

**1. Install WSL2** (PowerShell as Administrator):

```powershell
wsl --install
```

Restart when prompted. This installs Ubuntu by default.

**2. Open Ubuntu** from the Start menu (or `wsl` in any terminal).

**3. Run the installer inside WSL2:**

```bash
curl -fsSL https://raw.githubusercontent.com/Iestin/code-conductor/main/install.sh | bash
```

**Docker tip:** Install [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/) and enable the WSL2 backend in Settings → Resources → WSL Integration. This is more reliable than running Docker natively inside WSL2.

**Ollama tip:** Install [Ollama for Windows](https://ollama.com/download) natively — it runs faster than inside WSL2. The installer configures `OLLAMA_HOST=0.0.0.0` so WSL2 can reach it.

**4. Start the web UI** (inside WSL2):

```bash
code-conductor
```

Open `http://localhost:7842` in any Windows browser.

#### Option B — Connect to a remote server

If Code Conductor is already running on a Linux server (Raspberry Pi, Mac Mini, VPS), you just need a terminal and a browser.

**SSH:** Windows Terminal is built in on Windows 11 (or install it from the Microsoft Store). Connect with:

```bash
ssh your-username@your-server.local
```

**Web UI:** Open `http://your-server.local:7842` in any browser.

No local installation needed.

---

## First run

1. Start the web UI: `code-conductor` (or it's already running as a service on Linux)
2. Open `http://your-server:7842`
3. On the **New Job** page:
   - Select **Prompt** and type your task (e.g. `add input validation to the login form`)
   - Choose your project from the dropdown
   - Pick a local model and set agent count (start with 1–2 on lower-end hardware)
   - Click **Run**
4. You're redirected to the **Jobs** page — watch the live output stream
5. When done, review the pull request linked in the output

Jobs run inside tmux sessions on the server. Close your browser and come back later — the job keeps running and the logs are preserved.

---

## CLI usage

Use the `orch` alias to run `orchestrator.py` directly without the web UI:

```bash
# From a prompt
orch --source prompt:"add a hello world endpoint" \
     --project-dir ~/projects/personal/my-api

# From a markdown file
orch --source file:~/tasks/my-task.md \
     --project-dir ~/projects/personal/my-api

# From the next open issue (GitHub or GitLab, auto-detected)
orch --source github \
     --project-dir ~/projects/work/my-api \
     --account work

# Dry run — plan only, no agents, no commits
orch --source prompt:"refactor auth module" \
     --project-dir ~/projects/personal/my-api \
     --dry-run

# Plan mode — break a big feature into issues before executing
orch --source github-plan:"build a user authentication system" \
     --project-dir ~/projects/personal/my-api
```

**All flags:**

| Flag | Default | Description |
|---|---|---|
| `--source` | *(required)* | `prompt:"..."`, `file:path`, `github`, `github-plan:"..."`, `tasks-plan:"..."`, or `both-plan:"..."` |
| `--project-dir` | current dir | Path to the git repo root |
| `--account` | `personal` | Account name — must match a `~/.claude-<name>` credential directory |
| `--agents` | `2` | Max parallel Ollama agents |
| `--model` | `deepseek-coder:6.7b` | Ollama model name |
| `--dry-run` | off | Generate plan and stop — no agents, no commits, no git changes |
| `--no-pr` | off | Commit and push, but skip PR/MR creation |

### Plan mode vs dry-run

**Plan mode** (`--source github-plan:`, `tasks-plan:`, or `both-plan:`) decomposes a prompt into structured work items before executing:
- `github-plan:"..."` — creates GitHub/GitLab issues from the prompt, then picks up the first one
- `tasks-plan:"..."` — writes a `tasks.md` file, then runs the first task
- `both-plan:"..."` — does both (issues + tasks.md), then executes

Plan mode forces Claude-only execution (`--agents 1`, no local LLMs). Use it when you want to organise a large feature into trackable work items.

**Dry-run** (`--dry-run`) generates the execution plan (branch name, subtasks, file assignments) and then stops — no agents are run, no files are changed, no commits are made. Use it to preview what Code Conductor will do, or to verify your `CLAUDE.md` is set up correctly.

---

## Project setup

Each project needs a `CLAUDE.md` at its root. This file gives Claude context about the project during planning, review, and commit phases.

Copy the template and fill it in:

```bash
cp ~/code-conductor/CLAUDE.md.example ~/projects/personal/my-project/CLAUDE.md
nano ~/projects/personal/my-project/CLAUDE.md
```

The template has four required sections:

1. **Overview** — what the project does, its tech stack, how the codebase is organised
2. **Coding conventions** — naming, error handling, import style, test structure
3. **Build & test commands** — Claude runs these during review to verify the implementation
4. **Code Conductor instructions** — pre-filled JSON format and partitioning rules; keep this section intact

Projects live under `~/projects/` grouped by account name:

```
~/projects/
├── personal/
│   └── my-api/           ← git repo with CLAUDE.md
├── work/
│   └── company-service/  ← git repo with CLAUDE.md
└── client-acme/
    └── their-app/        ← git repo with CLAUDE.md
```

---

## Accounts

Code Conductor supports any number of named accounts. The account name can be anything — `personal`, `work`, `client-acme`, `freelance`, etc. Each account has its own Claude credentials and source control credentials stored separately.

Credentials are stored in:
```
~/.claude-{account}/         ← Claude Code config
~/.config/gh-{account}/      ← GitHub CLI (gh) config
~/.config/glab-{account}/    ← GitLab CLI (glab) config  (GitLab accounts only)
```

The **platform** (GitHub, GitLab, or Bitbucket) is auto-detected from the credential directories:
- `~/.config/gh-{account}/hosts.yml` present → **GitHub**
- `~/.config/glab-{account}/config.yml` present → **GitLab**
- Neither → **Bitbucket** (uses git credential store)

Projects live under `~/projects/` grouped by account name:

```
~/projects/
├── personal/          ← GitHub account
│   └── my-api/
├── work/              ← Bitbucket account
│   └── company-service/
└── client-acme/       ← another GitHub or GitLab account
    └── their-app/
```

The installer sets up the `personal` account interactively. To add another account, follow the source control setup steps below for your platform.

---

## Source control

### GitHub

Code Conductor uses the `gh` CLI (already in the `claude-base` Docker image).

**Set up a GitHub account:**

```bash
# Authenticate Claude Code
CLAUDE_CONFIG_DIR=~/.claude-personal claude
# Sign in, then /quit

# Authenticate gh CLI (inside container)
docker run -it --rm \
    -v ~/.claude-personal:/root/.claude \
    -v ~/.config/gh-personal:/root/.config/gh \
    claude-base bash
# Inside:
# claude       ← authenticate, then /quit
# gh auth login ← GitHub.com, HTTPS, paste token
```

After this, `~/.config/gh-personal/hosts.yml` will exist → Code Conductor detects GitHub.

**Supported:** issue listing, issue/label creation, PR creation, repo cloning, repo listing in UI.

---

### GitLab

Code Conductor uses the `glab` CLI (in the `claude-base` Docker image and installed on the host by `install.sh`).

**Set up a GitLab account:**

```bash
mkdir -p ~/.claude-gitlab ~/.config/glab-gitlab

# Authenticate Claude Code
CLAUDE_CONFIG_DIR=~/.claude-gitlab claude
# Sign in, then /quit

# Authenticate glab (inside container)
docker run -it --rm \
    -v ~/.claude-gitlab:/root/.claude \
    -v ~/.config/glab-gitlab:/root/.config/glab-cli \
    claude-base bash
# Inside:
# claude          ← authenticate, then /quit
# glab auth login ← gitlab.com, HTTPS, paste personal access token
```

After this, `~/.config/glab-gitlab/config.yml` will exist → Code Conductor detects GitLab.

**Supported:** issue listing, issue/label creation, MR creation, repo cloning, repo listing in UI.

Then add a project directory and you're ready:

```bash
mkdir -p ~/projects/gitlab
orch --source prompt:"add a login page" \
     --project-dir ~/projects/gitlab/my-app \
     --account gitlab
```

---

### Bitbucket

Code Conductor uses git credential store for Bitbucket (no Bitbucket CLI is used).

**Set up a Bitbucket account:**

```bash
mkdir -p ~/.claude-work ~/.config/gh-work

# Authenticate Claude Code
CLAUDE_CONFIG_DIR=~/.claude-work claude
# Sign in, then /quit

# Store Bitbucket credentials (inside container)
docker run -it --rm \
    -v ~/.claude-work:/root/.claude \
    -v ~/.config/gh-work:/root/.config/gh \
    claude-base bash
# Inside:
# claude       ← authenticate, then /quit
# echo "https://YOUR_USERNAME:YOUR_APP_PASSWORD@bitbucket.org" \
#     > /root/.config/gh/.git-credentials
# git config --global credential.helper \
#     "store --file /root/.config/gh/.git-credentials"
# git config --global user.name "Your Name"
# git config --global user.email "you@company.com"
```

After this, `~/.config/gh-work/.git-credentials` exists but no `hosts.yml` → Code Conductor detects Bitbucket.

**Supported:** git push/pull, repo cloning. Issue tracking and PR creation must be done manually in the Bitbucket web UI.

---

## Upgrading

```bash
# Pull latest Code Conductor
git -C ~/code-conductor pull

# Update Python dependencies
~/code-conductor/.venv/bin/pip install --upgrade httpx flask

# Update Claude Code
npm update -g @anthropic-ai/claude-code

# Update Ollama models
ollama pull deepseek-coder:6.7b

# Rebuild Docker base image (picks up Node/npm updates)
docker build --no-cache -t claude-base ~/docker/claude-base/
```

---

## Using with Hooty AI

[Hooty AI](https://github.com/Iestin/hooty-ai) is an optional middleware layer that sits between Code Conductor and Ollama. It adds system prompt injection, smart model routing, web search, and other tool capabilities to all Ollama requests.

To route Code Conductor through Hooty AI, set the `OLLAMA_BASE` environment variable:

```bash
export OLLAMA_BASE=http://localhost:7840
```

For the web UI service, add it to the LaunchAgent plist (macOS) or systemd unit (Linux):

**macOS** (`~/Library/LaunchAgents/com.code-conductor.ui.plist`):
```xml
<key>EnvironmentVariables</key>
<dict>
    <key>OLLAMA_BASE</key>
    <string>http://localhost:7840</string>
</dict>
```

**Linux** (`/etc/systemd/system/code-conductor-ui.service`):
```ini
Environment=OLLAMA_BASE=http://localhost:7840
```

Code Conductor uses Ollama's `/api/generate`, `/api/chat`, `/api/tags`, and `/api/show` endpoints — all of which Hooty AI proxies transparently.

---

## Troubleshooting

**`claude` errors out or behaves interactively when it shouldn't**
Run `claude --help` and verify the flags. Update the constants at the top of `orchestrator.py` (`CLAUDE_CMD`, `CLAUDE_FLAGS`, `CLAUDE_PROMPT_FLAG`) to match your installed version.

**Account switching routes both accounts to the same Claude session**
`CLAUDE_CONFIG_DIR` isn't respected by your version of Claude Code. In `orchestrator.py`, uncomment the `HOME`-override fallback block in `_build_env()` and comment out the `CLAUDE_CONFIG_DIR` lines. Also uncomment the `import tempfile`, `import shutil`, and `import atexit` lines.

**Ollama not reachable from inside Docker containers**
Check the systemd override is applied: `sudo systemctl show ollama --property=Environment`. It should show `OLLAMA_HOST=0.0.0.0`. If not, re-run the override setup and `sudo systemctl restart ollama`.

**`docker: permission denied`**
Log out and back in after installation (or run `newgrp docker` in the current shell) for the group change to take effect.

**Model not found**
```bash
ollama pull <model-name>   # e.g. ollama pull deepseek-coder:6.7b
ollama list                # see what's available
```

**Port 7842 already in use**
```bash
lsof -ti :7842 | xargs kill
```

**Port 7842 not reachable from other devices**
```bash
sudo ufw allow 7842/tcp
sudo ufw reload
```

**Claude returns no plan or unparseable JSON**
Add this to the `## Code Conductor Instructions` section of your project's `CLAUDE.md`: *"Respond with ONLY a JSON object — no prose, no markdown fences."*

**Agent timeout**
Reduce `--agents` (fewer parallel agents = more RAM per model), or switch to a smaller model. Check `free -h` while a job runs to see if RAM is exhausted.
