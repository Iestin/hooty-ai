# Hooty AI

[![CI](https://github.com/Iestin/hooty-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/Iestin/hooty-ai/actions/workflows/ci.yml)

A local AI workspace built on [Ollama](https://ollama.com). Hooty gives your local models tools, web search, memory, and a knowledge base, and puts them behind a chat app, a coding pipeline, and a management dashboard. Everything runs on your own machine.

![Hooty's Chat app: qwen3:8b uses the calculator tool to split a dinner bill, with the tool's result expanded](docs/screenshots/chat.png)

| Section | What it's for |
|---|---|
| **Chat** | Conversations with any local model: streaming answers, visible tool use, image and file attachments, chat search |
| **Code** | Turns a task into a reviewed pull request: Claude Code plans and reviews, local models draft in parallel (powered by Code Conductor) |
| **Manage** | Models (capabilities detected from Ollama), system prompt, routing, memories, documents, and Code's accounts and prompts |
| **Help** | Plain-language guide: what tools are, memory, documents, choosing a model (from your installed models), Code's options, privacy, troubleshooting |
| **API** | Ollama-compatible, so any Ollama app can use Hooty's tools and memory just by changing its URL |

```
 Chat · Code · Manage (web)   other Ollama apps
          │                          │  Ollama API
          ▼                          ▼
   Hooty :7840   system prompt · tools · memory · knowledge · routing
          │  Ollama API
          ▼
   Ollama :11434   model inference
```

## Screenshots

Taken from a demo instance with sample data. Code's screenshots are in [Code](#code).

| | |
|---|---|
| ![A chat where the model searches the user's uploaded garden plan and cites it](docs/screenshots/chat-documents.png) | ![Manage → Models: installed models with capabilities read from Ollama](docs/screenshots/manage-models.png) |
| **Chat** answers from your own documents and cites the file | **Manage → Models**: capabilities and context length come from Ollama |
| ![Manage → Memory: saved facts about the user, each with a Forget button](docs/screenshots/manage-memory.png) | ![Manage → Accounts: a GitHub and a Bitbucket account, each signed in](docs/screenshots/manage-accounts.png) |
| **Manage → Memory**: facts saved only when you ask | **Manage → Accounts**: each account has its own logins and projects |

![Help page: what each section does and a table of tools with example questions](docs/screenshots/help.png)
<p align="center"><b>Help</b> explains tools, memory, documents, and Code in plain language</p>

## Features

- **Chat app.** Saved conversations, streaming replies, tool steps you can expand, collapsible model thinking, images for vision models, text attachments, retry and stop, auto-generated titles, and search across chats.
- **Drop-in proxy.** Speaks the Ollama API (`/api/chat`, `/api/generate`, `/api/tags`, ...), so clients only change their base URL.
- **Tools for every model.** Models with native tool calling get a streaming tool loop. Models without it get relevant tool results injected up front.
- **Zero model setup.** Capabilities (tools, vision, thinking) and context length are read from Ollama, not configured by hand.
- **Streaming throughout.** Answers stream token by token, even when the model calls tools along the way.
- **Smart routing.** `GET /api/route?message=...` picks a model by task type (coding, vision, reasoning, chat).
- **Memory, on request.** Say "remember that…" and every model knows it in future chats. Nothing is saved unless you ask; review and delete facts in Manage.
- **Knowledge base.** Upload notes, docs, code, or PDFs; models search them when you ask about your documents (SQLite full-text search, no extra services).
- **Code.** Give it a task (a prompt, a Markdown file, or a GitHub/GitLab issue) and it plans, drafts, reviews, commits, and opens a pull request. Jobs keep running when you close the browser. **Reviews** lets Claude review open pull requests, fix the feedback, and merge. A **coding chat** lets a local model read, search, edit, and commit in a project.
- **Manage.** Models, the system prompt, routing, memories, documents, and Code's accounts and prompts in one place.
- **One config file.** `hooty.yaml` with environment variable overrides.

## Quick start

Requires Python 3.10+, git, and [Ollama](https://ollama.com) with at least one model. Install them first:

```bash
# macOS (Homebrew)
brew install python git ollama && brew services start ollama

# Linux (Debian/Ubuntu; use your distro's package manager elsewhere)
sudo apt install python3 python3-venv git
curl -fsSL https://ollama.com/install.sh | sh

# Then, on either
ollama pull qwen3:8b
```

On Windows, use WSL2 (see [Windows](#windows-wsl2) below). Then install Hooty:

```bash
git clone https://github.com/Iestin/hooty-ai.git
cd hooty-ai
python3 -m venv .venv
.venv/bin/pip install -e '.[pdf]'   # [pdf] adds PDF support for the knowledge base
.venv/bin/hooty-ai password   # choose the password for the web UI
.venv/bin/hooty-ai
```

Open <http://localhost:7840>, sign in, and start chatting (Manage is in the top bar). The API works too:

```bash
curl localhost:7840/api/chat -d '{
  "model": "qwen3:8b",
  "messages": [{"role": "user", "content": "What is 1234 * 5678?"}]
}'
```

To start Hooty automatically, see [Running as a service](#running-as-a-service): `./install.sh` on macOS, a systemd service on Linux.

### Windows (WSL2)

Hooty runs on Windows through WSL2, Windows' built-in Linux. Running it directly on Windows isn't supported: Chat and Manage may work, but Code needs Linux or macOS.

1. In PowerShell as administrator, run `wsl --install`, restart, and finish creating your Ubuntu user.
2. Open **Ubuntu** from the Start menu and follow the Linux steps above. Install Ollama inside Ubuntu too; NVIDIA GPUs work there with the normal Windows driver.
3. Open <http://localhost:7840> in your Windows browser.

To reach Hooty from other devices (see [Use it from other devices](#use-it-from-other-devices)), WSL needs mirrored networking, because by default it sits behind its own private network:

1. Create `%UserProfile%\.wslconfig` with:
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
2. In PowerShell as administrator, allow Hooty's port through WSL's firewall:
   ```powershell
   New-NetFirewallHyperVRule -Name Hooty -DisplayName "Hooty AI" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 7840
   ```
3. Run `wsl --shutdown`, then open Ubuntu again.
4. For Tailscale, install the normal Windows app (not the Linux one inside Ubuntu). Other devices use the Windows PC's name.

WSL can shut down after you close its last terminal, which stops Hooty. Keep an Ubuntu window open while you use it.

## How it works

Every `/api/chat` request goes through the same steps:

1. **Look up the model** in the registry (capabilities come from Ollama's `/api/show`).
2. **Check images:** a request with images for a model without vision gets a clear error that names the vision models you have installed.
3. **Add the system prompt** (date, your name, instructions), merged with any system prompt the client sent.
4. **Apply model defaults** such as a saved temperature.
5. **Choose a tool strategy:**

| Model | Strategy |
|---|---|
| Supports tool calling (e.g. `qwen3`, `cogito`) | **Tool loop.** The model gets tool definitions. Its text streams to you as it's generated; when it calls a tool, Hooty AI runs it, adds the result, and continues. Repeated calls and unknown tools are caught, and the last round offers no tools so the model must answer. |
| No tool calling (e.g. `gemma3`) | **Context injection.** Hooty AI looks for clear signals in your message (time-sensitive words, math, URLs, file paths or documents you ask about, "remember that…"), runs those tools first, and adds the results to the system prompt, capped at ~25% of the context window. |
| Client sent its own `tools` | **Pass-through.** The client runs its own tools, so Hooty AI forwards them untouched. |

Responses are always streamed from Ollama. With `"stream": false`, the chunks are merged into one reply, exactly like Ollama does.

## Tools

| Tool | What it does |
|---|---|
| `web_search` | Brave Search API, or DuckDuckGo without an API key |
| `read_webpage` | Fetches a URL and extracts the readable text |
| `get_current_datetime` | Date, time, and timezone (uses `user.timezone` if set) |
| `calculate` | Math via a parser, never `eval` |
| `read_file`, `list_files` | Local files, only inside `files.allowed_paths` |
| `memory_store`, `memory_search`, `memory_delete` | Facts about you, saved only when you ask (`data/memory.json`) |
| `search_knowledge` | Searches your uploaded documents (offered once you've uploaded some) |
| `python_execute` | Runs Python in a restricted subprocess. **Off by default.** |

## Configuration

Settings live in `data/hooty.yaml` (or `$HOOTY_DATA_DIR/hooty.yaml`). Every key is optional; see [`hooty.example.yaml`](hooty.example.yaml) for all options and defaults. Highlights:

```yaml
user:
  name: Sam
  timezone: America/Toronto
routing:
  default: qwen3:8b
  coding: qwen2.5-coder:14b
files:
  allowed_paths: [~/Documents, ~/Desktop]
search:
  brave_api_key: ""      # optional
python:
  enabled: false
```

Environment variables override the file:

| Variable | Setting | Default |
|---|---|---|
| `HOOTY_HOST` | Bind address | `0.0.0.0` (your LAN) |
| `HOOTY_PORT` | Port | `7840` |
| `OLLAMA_BASE` | Ollama URL | `http://localhost:11434` |
| `HOOTY_DATA_DIR` | Data folder | `./data` |
| `BRAVE_API_KEY` | Brave Search key (never written to disk) | none |

Manage can change the system prompt, your name and timezone, routing, and search toggles. It **cannot** change file access or Python execution; those can only be changed in the file.

Upgrading from an older version? An existing `data/rules.yaml` is migrated into `hooty.yaml` automatically, and your model notes in `data/models.yaml` are kept.

## Code

Code turns a task into a reviewed pull request. It's powered by [Code Conductor](https://github.com/Iestin/code-conductor), now part of Hooty (its history is kept in this repo). Claude Code is the senior engineer; your local Ollama models are fast, free draft workers.

```
task (prompt · tasks.md · issue)
  1. Plan     Claude Code reads the project's CLAUDE.md and splits the task into subtasks,
              giving each one its own files (no two subtasks write the same file)
  2. Branch   git checkout -b <branch> from an up-to-date main
  3. Draft    local Ollama agents write their files in parallel
  4. Review   Claude Code fixes bugs, does the hard subtasks itself, and runs the tests
  5. Ship     commit, push, and open a pull request (GitHub) or merge request (GitLab)
```

![Code → Jobs: the new-job form next to a finished job's live log, from planning to opening pull request #7](docs/screenshots/code-jobs.png)

On the **Code** page, pick an account and project, describe the task, and start a job. The log streams live; you can stop, retry, or remove jobs. **Plan** mode instead breaks a big feature into issues and/or a `tasks.md`. Options: **Dry run** (plan only), **Skip PR**, and **Local only** (a "senior" Ollama model replaces Claude; it's also the fallback when Claude is unavailable). **+ New project** and **Clone project** set up repos.

The Code page has sub-tabs, which you can link to: **Jobs** (`/code`), **Reviews** (`/code#reviews`), and **Chat** (`/code/chat`).

**Reviews.** Pick an account and project to list its open pull requests (GitHub and GitLab through `gh`/`glab`, Bitbucket through its REST API). Open one to see its diff, then:

- **Review with Claude** streams Claude Code's review (bugs, security, data integrity; not style) into an editable box. Add your own instructions and per-file comments. Drafts are saved as you go in `data/code/reviews/<account>/<project>/<number>.json`.
- **Post review** as a comment, approval, or change request.
- **Fix with Claude** checks out the PR branch, lets Claude address the review and comments and commit, pushes the branch, and switches the project back to the branch it was on. It refuses to start if the project has uncommitted changes.
- **Merge** with a merge commit (the default), squash, or rebase, optionally deleting the branch.

![Code → Reviews: open pull requests on the left; on the right, PR #7 with Claude's editable review, Post review, Fix with Claude, and the diff with a file comment](docs/screenshots/code-reviews.png)

**Chat.** The Chat app, for one project at a time: pick an account and project in the sidebar, then chat with a local tool-calling model (e.g. `qwen3:8b`). These chats only appear here, never in the normal Chat tab, and only they get the project tools, on top of the usual ones (the project's `read_file` replaces the normal one in these chats):

![Code → Chat: qwen3:8b reads a file, edits it, and commits, with each tool step shown](docs/screenshots/code-chat.png)

| Tool | What it does |
|---|---|
| `list_directory`, `read_file`, `search_code` | Look around the project |
| `write_file`, `edit_file` (exact text replace) | Change files (not inside `.git`) |
| `git_status`, `git_diff`, `git_commit` | Local git; it never pushes, and repo hooks are skipped |
| `run_command` | Runs a program in the project. **Off by default** per chat: turn on **Allow commands** to offer it |

Every path is resolved inside the project first, so `..`, absolute paths, and symlinks can't leave it. `run_command` runs without a shell (`shlex.split`, so no pipes or `&&`), stops after 60 seconds, returns at most ~10 KB of output, and gets only a minimal environment (`PATH`, `HOME`, locale; no tokens or Hooty settings). These tools are never offered on the Ollama-compatible `/api/chat` or in normal chats.

**Accounts.** Each account (e.g. `personal`, `work`) has its own logins and projects:

| What | Where |
|---|---|
| Projects | `<code.projects_dir>/<account>/<project>`, default `~/projects` (set in `hooty.yaml`, not over the API) |
| Claude Code login | `~/.claude-<account>` |
| GitHub / GitLab / Bitbucket login | `~/.config/gh-<account>`, `~/.config/glab-<account>` |

Add, connect, and remove accounts in **Manage → Accounts** (an account can only be removed once it has no projects). **Manage → Prompts** edits the quality rules given to the local agents and the instructions given to the reviewer. Each project needs a `CLAUDE.md` describing it, its conventions, and its test commands.

**Requirements.** Code runs these on the server. If Claude Code isn't installed, the Code page shows what to install instead of the job form.

| Program | Needed for |
|---|---|
| [Claude Code](https://www.anthropic.com/claude-code) (`npm install -g @anthropic-ai/claude-code`) | Planning, review, and commits (required, unless every job is Local only) |
| Git | Branches and commits (required) |
| [`gh`](https://cli.github.com) / [`glab`](https://gitlab.com/gitlab-org/cli) | Opening, reviewing, and merging pull/merge requests |
| Docker with a `claude-base` image | Issues, cloning, and repo lists run gh/glab in a container with the account's login |
| tmux | Jobs run in a tmux session you can `tmux attach -t hooty-code-<job id>` to; without it they run as background processes |

Jobs run `hooty-ai conduct` in the background, so you can also run the pipeline from a terminal:

```bash
hooty-ai conduct --source prompt:"add a health endpoint" --project-dir ~/projects/personal/my-api
hooty-ai conduct --source github:42 --project-dir ~/projects/work/service --account work
hooty-ai conduct --source tasks-plan:"user accounts" --project-dir ~/projects/personal/my-api --dry-run
```

Sources: `prompt:"..."`, `file:path`, `github` (next open issue), `github:<number>`, `github-plan:"..."`, `tasks-plan:"..."`, `both-plan:"..."`. Other options: `--agents`, `--agent-timeout`, `--model`, `--senior-model`, `--no-claude`, `--account`, `--repo`, `--dry-run`, `--no-pr` (`hooty-ai conduct --help`). The last run's model, agents, timeout, and account are remembered. Job logs, settings, and prompts are kept in `data/code/`.

## Coming from Cove Chat

Chat is the former Cove Chat, now part of Hooty (its history is kept in this repo). To bring your old conversations over, copy them into Hooty's data folder:

```bash
mkdir -p data/chats && cp ~/cove-chat/chats/*.json data/chats/
```

## Use it from other devices

Hooty listens on your whole network by default, so a phone, tablet, or laptop can open it in a browser and sign in. The server has to be on and awake (on macOS, turn off sleep in System Settings → Energy, or run `sudo pmset -a sleep 0`).

**On the same Wi-Fi:** open `http://<server-ip>:7840`. Find the IP with `ipconfig getifaddr en0` (macOS) or `hostname -I` (Linux).

**From anywhere, with [Tailscale](https://tailscale.com):** Tailscale is a free private network for your own devices. It encrypts traffic between them, so Hooty stays off the public internet and plain `http://` is safe.

1. Install Tailscale on the server and sign in:
   ```bash
   brew install --cask tailscale                       # macOS, then open the app and sign in
   curl -fsSL https://tailscale.com/install.sh | sh    # Linux
   sudo tailscale up
   ```
2. Install the Tailscale app on each phone or laptop and sign in with the same account.
3. Open `http://<server-name>:7840`. The name is shown in the Tailscale app or by `tailscale status`.

Optional extras:

| Want | Do this |
|---|---|
| An `https://` address (some phone browsers prefer it) | Turn on HTTPS in the Tailscale admin console under DNS, then run `tailscale serve --bg 7840`. Hooty is then at `https://<server-name>.<tailnet>.ts.net`. |
| Only Tailscale devices, not the rest of your Wi-Fi | Set `HOOTY_HOST` to the server's Tailscale IP (`tailscale ip -4`). If you use `tailscale serve`, set `HOOTY_HOST=127.0.0.1` instead. |
| Ollama apps on other devices | Point them at `http://<server-name>:7840` (see [Connecting apps](#connecting-apps)). |

## Connecting apps

Any Ollama client works. Set its Ollama URL to Hooty AI, for example:

```bash
export OLLAMA_BASE=http://localhost:7840
```

Code uses the Ollama URL from Hooty's settings.

## API

**Ollama-compatible:** `POST /api/chat`, `POST /api/generate`, `GET /api/tags`, `POST /api/show`, `GET /api/version`.

**Management:**

| Endpoint | Description |
|---|---|
| `GET /api/health` | Ollama connection status and model count |
| `GET /api/models` | All models with capabilities, context length, size, and notes |
| `GET /api/models/<name>` | One model |
| `PATCH /api/models/<name>` | Edit `display_name`, `notes`, `use_cases`, or `parameters` |
| `DELETE /api/models/<name>` | Delete a model from Ollama |
| `POST /api/models/pull` | Pull a model (`{"name": "..."}`), streams progress |
| `POST /api/models/sync` | Re-read models from Ollama |
| `GET /api/models/status` | Models currently loaded in memory |
| `GET /api/route?message=...` | Pick a model (`&task=coding` to skip detection, `&images=true` for vision) |
| `GET`/`PUT /api/rules` | Read or change the settings Manage can edit |
| `GET`/`POST /api/memory`, `DELETE /api/memory/<key>` | List, add, or forget memories |
| `GET`/`POST /api/knowledge`, `DELETE /api/knowledge/<id>` | List, upload (multipart `file`), or remove documents |
| `GET /api/knowledge/search?q=...` | Search documents directly |

## Security

- **The web UI needs a password.** Chat, Code, Manage, and their APIs require signing in. The password is set from the server's terminal with `hooty-ai password` (stored as a salted hash), so nobody on the network can claim it first. Repeated wrong guesses lock an address out for a minute, sessions use HTTP-only, SameSite cookies, and changing the password signs everyone out.
- **The Ollama-compatible API is open.** Ollama apps can't send credentials, so `/api/chat`, `/api/generate`, `/api/tags`, `/api/show`, and `/api/version` work without signing in. By default Hooty listens on your LAN (`0.0.0.0`); on networks you don't trust, set `HOOTY_HOST=127.0.0.1`. To reach Hooty away from home, use Tailscale (see [Use it from other devices](#use-it-from-other-devices)) rather than opening a port on your router.
- **File access** is limited to `files.allowed_paths`. Paths are fully resolved first, so `..` and symlinks can't escape. Binary files are skipped.
- **Python execution is off by default** and isn't a real sandbox: it blocks dangerous imports and limits CPU, file size, and child processes, but determined code can get around that. Only enable it on a machine where that's acceptable.
- **Sensitive settings can't be changed over the API**, so a request from your network can't widen file access or turn on Python.
- **The coding chat's tools are confined to the project** (see Code → Chat above); running commands is off until you switch it on for a chat.
- **Code runs Claude Code with `--dangerously-skip-permissions`** in the chosen project, so it can run commands there without asking. Only point it at repos you trust. Files written by local models must stay inside the project (paths are resolved first, so `..` and symlinks can't escape), and account, project, and job names from the browser are checked before they're used as paths. Reviews check PR numbers, review types, and merge methods against fixed lists, and pass review text to `gh`/`glab` as a single argument (never through a shell).

## Running as a service

**macOS:** `./install.sh` creates the venv and a LaunchAgent. Manage it with:

```bash
tail -f hooty-ai.log                                                        # logs
launchctl kickstart -k gui/$(id -u)/com.hooty.ai                            # restart
launchctl bootout gui/$(id -u)/com.hooty.ai                                 # stop
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.hooty.ai.plist  # start
```

**Linux (systemd user service):** after the quick start, create `~/.config/systemd/user/hooty-ai.service`:

```ini
[Unit]
Description=Hooty AI

[Service]
WorkingDirectory=%h/hooty-ai
ExecStart=%h/hooty-ai/.venv/bin/hooty-ai
Restart=on-failure

[Install]
WantedBy=default.target
```

Then turn it on, and let it run even when you're not logged in:

```bash
systemctl --user enable --now hooty-ai
sudo loginctl enable-linger $USER     # keep it running after you log out
journalctl --user -u hooty-ai -f      # logs
systemctl --user restart hooty-ai     # restart
```

On WSL this needs systemd, which new Ubuntu installs have on (check `/etc/wsl.conf` for `systemd=true`).

## Development

```bash
.venv/bin/pip install -e '.[dev]'   # adds pytest and ruff
.venv/bin/pytest                    # ~390 tests, no Ollama, Claude, or Docker needed
.venv/bin/ruff check . && .venv/bin/ruff format .
```

Tests run against an in-memory fake Ollama (`tests/fake_ollama.py`, built on httpx's `MockTransport`) and a temporary data folder, so they never touch your real models or settings. CI runs lint, format checks, and tests on Python 3.10 and 3.14 for every push.

### Project layout

```
hooty_ai/
  app.py          Flask app factory and HTTP routes
  auth.py         Password login for the web UI
  chat.py         Chat pipeline: system prompt, tool loop, streaming
  enhance.py      Context injection for models without tool calling
  knowledge.py    Document store and full-text search (SQLite FTS5)
  registry.py     Installed models, capabilities from Ollama, user notes
  router.py       Task detection and model routing
  settings.py     hooty.yaml + env vars
  ollama.py       HTTP client for Ollama
  prompts.py      System prompt and timezone handling
  tools/          One module per tool group, registered with @tool
  chat_app.py     Chat app: chat storage (incl. project chats) and streaming to the browser
  code/           Code: the pipeline behind `hooty-ai conduct` and the Code app
    pipeline.py   The run: plan, branch, agents, review, commit (and the CLI options)
    planning.py   Task sources, plans, and reading JSON from model replies
    prompts.py    Every prompt, plus the editable prompt context
    agents.py     Local Ollama agents and the senior-model fallback
    claude.py     Running Claude Code (and streaming it, with keep-alives)
    reviews.py    PR reviews: Claude's review and fix prompts, the fix flow, saved drafts
    chat_tools.py The coding chat's project tools (own registry, only for project chats)
    git_ops.py    Git commands
    platforms.py  GitHub, GitLab, Bitbucket: issues, PRs (list, view, review, merge), repos, logins
    paths.py      Credential folders, finding programs, safe paths
    jobs.py       Background jobs (tmux or a detached process) and their logs
    requirements.py  Which programs Code needs, for the setup guidance
    web.py        The /code page (Jobs and Reviews tabs), /code/chat, and the Code API
  templates/      base.html (top nav), chat, code, manage, help, and login pages
  static/         Per-page CSS/JS; vendor/ holds marked + DOMPurify for Markdown
```

### Adding a tool

Create a function in `hooty_ai/tools/` and decorate it. It's offered to tool-calling models automatically.

```python
import random

from .base import ToolContext, tool


@tool(
    "Roll a die with the given number of sides.",
    params={"sides": {"type": "integer", "description": "Number of sides"}},
    required=("sides",),
)
def roll_die(ctx: ToolContext, sides: int) -> str:
    return str(random.randint(1, sides))
```

Then import the module in `hooty_ai/tools/__init__.py`.

## License

[MIT](LICENSE)
