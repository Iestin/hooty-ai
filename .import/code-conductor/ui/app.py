#!/usr/bin/env python3
"""
Code Conductor Web UI
"""
from __future__ import annotations

import subprocess
import os
import json
import re
import shlex
import shutil
import time
import glob
import secrets
import queue
import threading
import urllib.request
import base64
from datetime import datetime
from flask import Flask, render_template, request, Response, stream_with_context, jsonify

from chat_tools import TOOL_DEFS, execute_tool, model_supports_tools

app = Flask(__name__)

OLLAMA_BASE       = os.environ.get("OLLAMA_BASE", "http://localhost:11434")
CONDUCTOR_PATH    = os.path.expanduser("~/code-conductor/orchestrator.py")
PROJECTS_BASE     = os.path.expanduser("~/projects")
RUNS_DIR          = os.path.expanduser("~/code-conductor/runs")
CONTEXT_FILE      = os.path.expanduser("~/code-conductor/prompt_context.json")
CONVERSATIONS_DIR = os.path.expanduser("~/code-conductor/conversations")
REVIEWS_DIR       = os.path.expanduser("~/code-conductor/reviews")

DEFAULT_AGENT_QUALITY_REQUIREMENTS = """\
1. CORRECTNESS — The code must work completely. No placeholders, no TODO stubs,
   no "implement later" comments. Every function must have a real implementation.

2. EFFICIENCY — Use appropriate data structures and algorithms. Avoid O(n²) when
   O(n) is straightforward. Don't make redundant calls or hold unnecessary state.

3. LANGUAGE STANDARDS — Write idiomatic code for the language. Use the standard
   library where it fits. Follow naming conventions (e.g. snake_case in Python,
   camelCase in JS). Use language features correctly (error handling, typing, etc).

4. READABILITY — Use clear variable and function names. Keep functions focused.
   Add a comment only where the intent is not obvious from the code itself.

5. CONSISTENCY — Match the patterns, naming, and style of the existing code shown
   in the context above exactly. A reviewer should not be able to tell which files
   you wrote vs which already existed.\
"""

DEFAULT_REVIEW_INSTRUCTIONS = """\
1. Implement any failed subtasks and all reserved tasks listed above.
2. Run the test suite if one exists. Fix any failures.
3. Review the diff and make ONLY the following categories of fix:
   - Actual bugs (wrong logic, off-by-one errors, null/undefined handling, etc.)
   - Syntax errors or code that will not run
   - Security vulnerabilities (injection, unvalidated input, exposed secrets, etc.)
   - Broken integration points (wrong function signature, missing import, etc.)
   - Genuine inefficiency that will cause real performance problems at scale
   - Code that does not satisfy the original task requirements
4. Do NOT touch code that is merely different from how you would write it.
   If the agent's code is correct and readable, leave it alone.
5. Do NOT refactor, rename, restructure, or add abstractions unless they are
   required to fix one of the problems listed above.
6. Do NOT add comments, docstrings, or type hints to agent-written code.
7. Do NOT commit yet. Just make the code correct and complete.

When done, output a brief summary of only what you actually changed and why.\
"""

# Resolve binary paths at startup — LaunchAgent/systemd environments have minimal PATH
def _find(name, *fallbacks):
    return shutil.which(name) or next((p for p in fallbacks if os.path.isfile(p)), name)

_DOCKER = _find("docker", "/usr/local/bin/docker", "/usr/bin/docker", "/opt/homebrew/bin/docker")
_TMUX   = _find("tmux",   "/usr/local/bin/tmux",   "/usr/bin/tmux",   "/opt/homebrew/bin/tmux")
_CLAUDE = _find("claude",
                "/usr/local/bin/claude",
                "/opt/homebrew/bin/claude",
                os.path.expanduser("~/.npm-global/bin/claude"),
                os.path.expanduser("~/.local/bin/claude"))
_GH     = _find("gh", "/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh")
_GLAB   = _find("glab", "/opt/homebrew/bin/glab", "/usr/local/bin/glab", "/usr/bin/glab")

MODELS = [
    "deepseek-coder:6.7b",
    "deepseek-coder-v2:16b-lite-instruct-q4_0",
    "codellama:7b",
]

# ─── Account / platform helpers ───────────────────────────────────────────────

def get_accounts() -> list[str]:
    """Discover accounts by scanning ~/projects/ subdirectories."""
    if not os.path.isdir(PROJECTS_BASE):
        return ["personal"]
    accounts = sorted(
        d for d in os.listdir(PROJECTS_BASE)
        if os.path.isdir(os.path.join(PROJECTS_BASE, d))
    )
    return accounts or ["personal"]

def detect_platform(account: str) -> str:
    """Return 'github', 'gitlab', or 'bitbucket' by inspecting credential dirs."""
    home = os.path.expanduser("~")
    marker = os.path.join(home, ".config", f"gh-{account}", ".platform")
    if os.path.exists(marker):
        with open(marker) as f:
            p = f.read().strip()
        if p in ("github", "gitlab", "bitbucket"):
            return p
    if os.path.exists(os.path.join(home, ".config", f"gh-{account}", "hosts.yml")):
        return "github"
    if os.path.exists(os.path.join(home, ".config", f"glab-{account}", "config.yml")):
        return "gitlab"
    return "bitbucket"

def get_projects() -> dict[str, list[str]]:
    projects = {}
    for account in get_accounts():
        path = os.path.join(PROJECTS_BASE, account)
        projects[account] = sorted(
            d for d in os.listdir(path)
            if os.path.isdir(os.path.join(path, d))
        ) if os.path.isdir(path) else []
    return projects

def get_account_details(account: str) -> dict:
    """Return full status info for an account."""
    home = os.path.expanduser("~")
    platform = detect_platform(account)

    claude_dir = os.path.join(home, f".claude-{account}")
    claude_ok  = os.path.exists(os.path.join(claude_dir, ".credentials.json"))

    gh_dir     = os.path.join(home, ".config", f"gh-{account}")
    glab_dir   = os.path.join(home, ".config", f"glab-{account}")
    sc_ok      = (
        os.path.exists(os.path.join(gh_dir, "hosts.yml")) or
        os.path.exists(os.path.join(glab_dir, "config.yml")) or
        os.path.exists(os.path.join(gh_dir, ".git-credentials"))
    )

    projects_dir = os.path.join(PROJECTS_BASE, account)
    project_count = len([
        d for d in (os.listdir(projects_dir) if os.path.isdir(projects_dir) else [])
        if os.path.isdir(os.path.join(projects_dir, d))
    ])

    return {
        "name":          account,
        "platform":      platform,
        "claude_ok":     claude_ok,
        "sc_ok":         sc_ok,
        "project_count": project_count,
        "claude_dir":    claude_dir,
        "gh_dir":        gh_dir,
    }

def parse_git_credentials(account: str) -> tuple[str | None, str | None]:
    creds_path = os.path.expanduser(f"~/.config/gh-{account}/.git-credentials")
    if not os.path.exists(creds_path):
        return None, None
    with open(creds_path) as f:
        line = f.read().strip()
    m = re.match(r'https://([^:]+):([^@]+)@', line)
    if m:
        return m.group(1), m.group(2)
    return None, None

def _read_gitlab_token(account: str) -> str | None:
    config_path = os.path.expanduser(f"~/.config/glab-{account}/config.yml")
    if os.path.exists(config_path):
        with open(config_path) as f:
            for line in f:
                if "token:" in line:
                    return line.split("token:", 1)[1].strip().strip('"').strip("'")
    return os.environ.get("GITLAB_TOKEN")

def get_github_repos(account: str) -> tuple[list[str], str | None]:
    gh_creds = os.path.expanduser(f"~/.config/gh-{account}")
    try:
        result = subprocess.run(
            [
                _DOCKER, "run", "--rm",
                "-v", f"{gh_creds}:/root/.config/gh:ro",
                "claude-base",
                "gh", "repo", "list", "--json", "nameWithOwner", "--limit", "100"
            ],
            capture_output=True, text=True, timeout=60
        )
        if result.returncode == 0:
            return [r["nameWithOwner"] for r in json.loads(result.stdout)], None
        return [], result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
    except Exception as e:
        return [], str(e)

def get_gitlab_repos(account: str) -> list[str]:
    token = _read_gitlab_token(account)
    if not token:
        return []
    repos = []
    page = 1
    while True:
        url = f"https://gitlab.com/api/v4/projects?membership=true&per_page=100&page={page}"
        try:
            req = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            if not data:
                break
            repos.extend(p["path_with_namespace"] for p in data)
            page += 1
        except Exception:
            break
    return sorted(repos)

def get_bitbucket_repos(account: str) -> list[str]:
    username, password = parse_git_credentials(account)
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
        [_TMUX, "has-session", "-t", tmux_session_name(job_id)],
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

_HEARTBEAT = "\x00HEARTBEAT"  # sentinel yielded when idle; converted to SSE comment
_CLAUDE_HEARTBEAT_SECS = 15  # send SSE keep-alive comment every N seconds of silence


def _stream_claude_sse(proc, token_sink=None, emit_done=True):
    """Yield SSE data events from a Claude subprocess, with heartbeats to keep
    the connection alive during long silent periods (e.g. tool use in --print mode).

    Args:
        proc: A subprocess.Popen with stdout=PIPE.
        token_sink: Optional list to append raw token strings to.
        emit_done: If True, yield the final ``{"done": true}`` SSE event.

    Yields SSE-formatted strings: ``data: {...}\\n\\n`` for tokens,
    ``": keep-alive\\n\\n"`` as heartbeats.
    """
    q = queue.Queue()
    _SENTINEL = object()

    def _reader():
        try:
            for line in proc.stdout:
                q.put(line)
        finally:
            q.put(_SENTINEL)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    while True:
        try:
            line = q.get(timeout=_CLAUDE_HEARTBEAT_SECS)
        except queue.Empty:
            yield ": keep-alive\n\n"
            continue
        if line is _SENTINEL:
            break
        if token_sink is not None:
            token_sink.append(line)
        yield f"data: {json.dumps({'token': line})}\n\n"

    proc.wait()
    if proc.returncode != 0:
        err = (proc.stderr.read() if proc.stderr else "")[:300]
        err_token = f"[Claude error: {err}]"
        if token_sink is not None:
            token_sink.append(err_token)
        yield f"data: {json.dumps({'token': err_token})}\n\n"
    if emit_done:
        yield f"data: {json.dumps({'done': True})}\n\n"


def stream_log(log_path, job_id):
    """Tail a log file, yielding lines. Stops on sentinel or tmux session ending.
    Yields _HEARTBEAT periodically while idle so the SSE connection stays alive."""
    for _ in range(10):
        if os.path.exists(log_path):
            break
        time.sleep(0.3)

    if not os.path.exists(log_path):
        yield "ERROR: Log file not found"
        return

    with open(log_path, "r") as f:
        idle_ticks = 0
        while True:
            line = f.readline()
            if line:
                idle_ticks = 0
                line = line.rstrip("\n")
                if line.startswith("__ORCH_DONE__"):
                    code = line.split(":", 1)[-1] if ":" in line else "?"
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
                idle_ticks += 1
                if idle_ticks % 50 == 0:  # every ~15 seconds of silence
                    yield _HEARTBEAT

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

@app.route("/context")
def context_page():
    return render_template("context.html")

@app.route("/accounts")
def accounts_page():
    return render_template("accounts.html")

@app.route("/api/accounts/details")
def api_accounts_details():
    return jsonify([get_account_details(a) for a in get_accounts()])

@app.route("/api/accounts/create", methods=["POST"])
def api_accounts_create():
    body    = request.get_json(force=True)
    name    = (body.get("name") or "").strip().lower()
    platform = body.get("platform", "github")
    if not name or not re.match(r'^[a-z0-9][a-z0-9\-]*$', name):
        return jsonify({"error": "Invalid account name (lowercase letters, numbers, hyphens only)"}), 400
    home = os.path.expanduser("~")
    os.makedirs(os.path.join(PROJECTS_BASE, name), exist_ok=True)
    os.makedirs(os.path.join(home, f".claude-{name}"), exist_ok=True)
    os.makedirs(os.path.join(home, ".config", f"gh-{name}"), exist_ok=True)
    if platform == "gitlab":
        os.makedirs(os.path.join(home, ".config", f"glab-{name}"), exist_ok=True)
    marker_path = os.path.join(home, ".config", f"gh-{name}", ".platform")
    with open(marker_path, "w") as f:
        f.write(platform)
    return jsonify(get_account_details(name))

@app.route("/api/accounts/<account>/auth/sc", methods=["POST"])
def api_accounts_auth_sc(account: str):
    body     = request.get_json(force=True)
    token    = (body.get("token") or "").strip()
    username = (body.get("username") or "").strip()
    platform = (body.get("platform") or "").strip()
    home     = os.path.expanduser("~")

    if not token:
        return jsonify({"error": "Token is required"}), 400
    if platform not in ("github", "gitlab", "bitbucket"):
        return jsonify({"error": "Unknown platform"}), 400

    try:
        if platform == "github":
            req = urllib.request.Request(
                "https://api.github.com/user",
                headers={"Authorization": f"token {token}", "User-Agent": "code-conductor"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                user_data = json.loads(resp.read())
            gh_user = user_data.get("login", username or "unknown")
            gh_dir  = os.path.join(home, ".config", f"gh-{account}")
            os.makedirs(gh_dir, exist_ok=True)
            hosts_content = (
                f"github.com:\n"
                f"    oauth_token: {token}\n"
                f"    user: {gh_user}\n"
                f"    git_protocol: https\n"
            )
            with open(os.path.join(gh_dir, "hosts.yml"), "w") as f:
                f.write(hosts_content)

        elif platform == "gitlab":
            req = urllib.request.Request(
                "https://gitlab.com/api/v4/user",
                headers={"PRIVATE-TOKEN": token, "User-Agent": "code-conductor"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                json.loads(resp.read())
            glab_dir = os.path.join(home, ".config", f"glab-{account}")
            os.makedirs(glab_dir, exist_ok=True)
            config_content = (
                f"git_protocol: https\n"
                f"api_protocol: https\n"
                f"hosts:\n"
                f"  gitlab.com:\n"
                f"    token: {token}\n"
                f"    api_host: gitlab.com\n"
                f"    git_protocol: https\n"
                f"    api_protocol: https\n"
            )
            with open(os.path.join(glab_dir, "config.yml"), "w") as f:
                f.write(config_content)

        elif platform == "bitbucket":
            if not username:
                return jsonify({"error": "Username is required for Bitbucket"}), 400
            credentials = base64.b64encode(f"{username}:{token}".encode()).decode()
            req = urllib.request.Request(
                "https://api.bitbucket.org/2.0/user",
                headers={"Authorization": f"Basic {credentials}", "User-Agent": "code-conductor"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                json.loads(resp.read())
            gh_dir = os.path.join(home, ".config", f"gh-{account}")
            os.makedirs(gh_dir, exist_ok=True)
            with open(os.path.join(gh_dir, ".git-credentials"), "w") as f:
                f.write(f"https://{username}:{token}@bitbucket.org\n")

    except urllib.error.HTTPError as e:
        return jsonify({"error": f"Authentication failed: {e.code} {e.reason}"}), 400
    except Exception as e:
        return jsonify({"error": f"Request failed: {str(e)}"}), 500

    return jsonify(get_account_details(account))

@app.route("/api/context", methods=["GET"])
def api_context_get():
    data = {"agent_quality_requirements": DEFAULT_AGENT_QUALITY_REQUIREMENTS,
            "review_instructions": DEFAULT_REVIEW_INSTRUCTIONS}
    if os.path.exists(CONTEXT_FILE):
        try:
            saved = json.loads(open(CONTEXT_FILE).read())
            data["agent_quality_requirements"] = saved.get("agent_quality_requirements", data["agent_quality_requirements"])
            data["review_instructions"] = saved.get("review_instructions", data["review_instructions"])
        except Exception:
            pass
    return jsonify(data)

@app.route("/api/context", methods=["POST"])
def api_context_save():
    body = request.get_json(force=True)
    with open(CONTEXT_FILE, "w") as f:
        json.dump({
            "agent_quality_requirements": body.get("agent_quality_requirements", DEFAULT_AGENT_QUALITY_REQUIREMENTS),
            "review_instructions": body.get("review_instructions", DEFAULT_REVIEW_INSTRUCTIONS),
        }, f, indent=2)
    return jsonify({"ok": True})

@app.route("/api/context/reset", methods=["POST"])
def api_context_reset():
    defaults = {"agent_quality_requirements": DEFAULT_AGENT_QUALITY_REQUIREMENTS,
                "review_instructions": DEFAULT_REVIEW_INSTRUCTIONS}
    with open(CONTEXT_FILE, "w") as f:
        json.dump(defaults, f, indent=2)
    return jsonify(defaults)

@app.route("/api/run-config")
def api_run_config():
    path = os.path.expanduser("~/code-conductor/run_config.json")
    if os.path.exists(path):
        try:
            return jsonify(json.loads(open(path).read()))
        except Exception:
            pass
    return jsonify({})

_tool_capable_cache: dict[str, bool] = {}

def _is_tool_capable(model: str) -> bool:
    """Check if an Ollama model supports tool calling (cached per session)."""
    if model not in _tool_capable_cache:
        _tool_capable_cache[model] = model_supports_tools(model)
    return _tool_capable_cache[model]

@app.route("/api/models")
def api_models():
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=3) as resp:
            data = json.loads(resp.read())
        models = []
        for m in sorted(data.get("models", []), key=lambda x: x["name"]):
            name = m["name"]
            models.append({
                "name": name,
                "supports_tools": _is_tool_capable(name),
            })
        return jsonify(models)
    except Exception:
        return jsonify([])

@app.route("/api/accounts")
def api_accounts():
    return jsonify([
        {"name": a, "platform": detect_platform(a)}
        for a in get_accounts()
    ])

@app.route("/api/projects/<account>")
def api_projects(account):
    return jsonify(get_projects().get(account, []))

@app.route("/api/repos/<account>")
def api_repos(account):
    platform = detect_platform(account)
    if platform == "github":
        repos, err = get_github_repos(account)
        if err:
            return jsonify({"error": err}), 500
        return jsonify(repos)
    elif platform == "gitlab":
        return jsonify(get_gitlab_repos(account))
    else:
        return jsonify(get_bitbucket_repos(account))

# Legacy aliases kept for backwards compatibility
@app.route("/api/github-repos")
def api_github_repos():
    repos, _ = get_github_repos("personal")
    return jsonify(repos)

@app.route("/api/bitbucket-repos")
def api_bitbucket_repos():
    return jsonify(get_bitbucket_repos("work"))

@app.route("/run", methods=["POST"])
def run():
    try:
        return _run_inner()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

def _run_inner():
    mode              = request.form.get("mode", "task")
    source_type       = request.form.get("source_type", "prompt")
    prompt            = request.form.get("prompt", "").strip()
    task_file         = request.form.get("task_file", "").strip()
    github_issue_number = request.form.get("github_issue_number", "").strip()
    github_plan_prompt = request.form.get("github_plan_prompt", "").strip()
    plan_output       = request.form.get("plan_output", "github")
    account           = request.form.get("account", "personal")
    project           = request.form.get("project", "").strip()
    model             = request.form.get("model", "deepseek-coder:6.7b")
    senior_model      = request.form.get("senior_model", "").strip()
    agents            = request.form.get("agents", "2")
    agent_timeout     = request.form.get("agent_timeout", "300")
    dry_run           = request.form.get("dry_run") == "on"
    no_pr             = request.form.get("no_pr") == "on"
    no_claude         = request.form.get("no_claude") == "on"

    # Plan mode overrides: Claude-only (agents=1), always create PR
    if mode == "plan":
        agents = "1"
        no_pr = False

    # Validate required fields before launching
    if mode == "task":
        if source_type == "prompt" and not prompt:
            return jsonify({"ok": False, "error": "Prompt is required"}), 400
        if source_type == "file" and not task_file:
            return jsonify({"ok": False, "error": "File path is required when source is 'file'"}), 400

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
        source = f"github:{github_issue_number}" if github_issue_number else "github"

    # Build a short summary of the source for display
    if mode == "plan":
        source_summary = f"plan: {github_plan_prompt[:80]}"
    elif source_type == "prompt":
        source_summary = f"prompt: {prompt[:80]}"
    elif source_type == "file":
        source_summary = f"file: {task_file}"
    else:
        source_summary = f"github issue #{github_issue_number}" if github_issue_number else "github issue"

    project_dir = os.path.join(PROJECTS_BASE, account, project)

    cmd = [os.path.expanduser("~/code-conductor/.venv/bin/python"), CONDUCTOR_PATH,
           "--source", source, "--project-dir", project_dir,
           "--account", account, "--agents", agents,
           "--agent-timeout", agent_timeout]
    if senior_model:
        cmd.extend(["--senior-model", senior_model])

    # Only add --model if not in plan mode (plan mode is Claude-only, no local LLM)
    if mode != "plan":
        cmd.extend(["--model", model])

    if dry_run:    cmd.append("--dry-run")
    if no_pr:      cmd.append("--no-pr")
    if no_claude:  cmd.append("--no-claude")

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

    # Build shell command: run code-conductor, capture exit code, write sentinel
    shell_cmd = f'{cmd_str} 2>&1 | tee {shlex.quote(log_path)}; echo "__ORCH_DONE__:${{PIPESTATUS[0]}}" >> {shlex.quote(log_path)}'

    # Launch in tmux (detached)
    subprocess.run(
        [_TMUX, "new-session", "-d", "-s", session, "bash", "-c", shell_cmd],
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

@app.route("/api/jobs/<job_id>", methods=["DELETE"])
def api_job_delete(job_id):
    job = get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    if job.get("status") == "running":
        return jsonify({"error": "Cannot remove a running job"}), 400
    meta_path = os.path.join(RUNS_DIR, f"{job_id}.json")
    log_path = job.get("log", "")
    try:
        os.remove(meta_path)
    except FileNotFoundError:
        pass
    if log_path:
        try:
            os.remove(log_path)
        except FileNotFoundError:
            pass
    return jsonify({"ok": True})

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
            if line == _HEARTBEAT:
                yield ": keep-alive\n\n"   # SSE comment — invisible to client, keeps connection open
            elif line.startswith("EXIT:"):
                code = exit_code(line)
                yield sse("─" * 60)
                yield sse(f"Process exited with code {code}")
            else:
                yield sse(line)
        yield sse("__DONE__")

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/jobs/<job_id>/log")
def api_job_log(job_id):
    job = get_job(job_id)
    if not job:
        return "Job not found", 404
    log_path = job.get("log", "")
    if not log_path or not os.path.exists(log_path):
        return "Log not found", 404
    with open(log_path, "r") as f:
        content = f.read()
    lines = [l for l in content.splitlines() if not l.startswith("__ORCH_DONE__")]
    return "\n".join(lines), 200, {"Content-Type": "text/plain; charset=utf-8"}

@app.route("/api/jobs/<job_id>/stop", methods=["POST"])
def api_job_stop(job_id):
    if not is_job_running(job_id):
        return jsonify({"ok": False, "error": "Job is not running"})

    # Kill the tmux session
    subprocess.run([_TMUX, "kill-session", "-t", tmux_session_name(job_id)], capture_output=True)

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


@app.route("/api/jobs/<job_id>/retry", methods=["POST"])
def api_job_retry(job_id):
    """Re-launch a failed or completed job with the same command."""
    original = get_job(job_id)
    if not original:
        return jsonify({"ok": False, "error": "Job not found"}), 404
    if original.get("status") == "running":
        return jsonify({"ok": False, "error": "Job is still running"}), 400

    cmd_str = original.get("cmd")
    if not cmd_str:
        return jsonify({"ok": False, "error": "Original job has no command to retry"}), 400

    # Create a new job that re-runs the same command
    os.makedirs(RUNS_DIR, exist_ok=True)
    new_id = generate_job_id()
    log_path = os.path.join(RUNS_DIR, f"{new_id}.log")
    session = tmux_session_name(new_id)

    meta_path = os.path.join(RUNS_DIR, f"{new_id}.json")
    with open(meta_path, "w") as f:
        json.dump({
            "id": new_id,
            "project": original.get("project", ""),
            "account": original.get("account", ""),
            "mode": original.get("mode", "task"),
            "source_summary": original.get("source_summary", ""),
            "cmd": cmd_str,
            "log": log_path,
            "started": datetime.now().isoformat(),
            "status": "running",
            "retried_from": job_id,
        }, f)

    shell_cmd = f'{cmd_str} 2>&1 | tee {shlex.quote(log_path)}; echo "__ORCH_DONE__:${{PIPESTATUS[0]}}" >> {shlex.quote(log_path)}'
    subprocess.run(
        [_TMUX, "new-session", "-d", "-s", session, "bash", "-c", shell_cmd],
        capture_output=True,
    )

    return jsonify({"ok": True, "job_id": new_id})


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
        subprocess.run(["git", "config", "user.name", "CodeConductor"], cwd=project_dir)
        subprocess.run(["git", "config", "user.email", "code-conductor@ai-server.local"], cwd=project_dir)

        # Create README + initial commit
        with open(os.path.join(project_dir, "README.md"), "w") as f:
            f.write(f"# {name}\n")
        for cmd in [["git", "add", "."], ["git", "commit", "-m", "init"]]:
            for line in stream_proc(cmd, cwd=project_dir):
                if not line.startswith("EXIT:"):
                    yield sse(line)

        # Create remote repo and push
        platform = detect_platform(account)
        gh_creds = os.path.expanduser(f"~/.config/gh-{account}")
        glab_creds = os.path.expanduser(f"~/.config/glab-{account}")

        if platform == "github":
            yield sse(f"Creating GitHub repo '{name}' (private)...")
            user_result = subprocess.run(
                [_DOCKER, "run", "--rm",
                 "-v", f"{gh_creds}:/root/.config/gh:ro",
                 "claude-base", "gh", "api", "user", "--jq", ".login"],
                capture_output=True, text=True
            )
            gh_user = user_result.stdout.strip()
            create_cmd = [
                _DOCKER, "run", "--rm",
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

        elif platform == "gitlab":
            yield sse(f"Creating GitLab repo '{name}' (private)...")
            user_result = subprocess.run(
                [_DOCKER, "run", "--rm",
                 "-v", f"{glab_creds}:/root/.config/glab-cli:ro",
                 "claude-base", "glab", "api", "user", "--field", "login"],
                capture_output=True, text=True
            )
            glab_user = user_result.stdout.strip()
            create_cmd = [
                _DOCKER, "run", "--rm",
                "-v", f"{glab_creds}:/root/.config/glab-cli:ro",
                "claude-base",
                "glab", "repo", "create", name, "--private"
            ]
            for line in stream_proc(create_cmd):
                if line.startswith("EXIT:"):
                    if exit_code(line) != "0":
                        yield sse("WARNING: glab repo create failed — repo may already exist or glab auth needed")
                else:
                    yield sse(line)
            if glab_user:
                remote_url = f"https://gitlab.com/{glab_user}/{name}.git"
                for line in stream_proc(["git", "remote", "add", "origin", remote_url], cwd=project_dir):
                    if not line.startswith("EXIT:"):
                        yield sse(line)
                for line in stream_proc(["git", "push", "-u", "origin", "main"], cwd=project_dir):
                    if not line.startswith("EXIT:"):
                        yield sse(line)
                yield sse(f"✓ Remote: {remote_url}")

        else:  # bitbucket
            yield sse("ℹ Bitbucket repo creation not automated — create the repo manually and add the remote:")
            yield sse(f"  git remote add origin https://bitbucket.org/YOUR_ORG/{name}.git")
            yield sse(f"  git push -u origin main")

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

        platform = detect_platform(account)
        scrub = None

        if platform == "github":
            gh_creds = os.path.expanduser(f"~/.config/gh-{account}")
            projects_dir = os.path.join(PROJECTS_BASE, account)
            cmd = [
                _DOCKER, "run", "--rm",
                "-v", f"{gh_creds}:/root/.config/gh:ro",
                "-v", f"{projects_dir}:/workspace",
                "claude-base",
                "gh", "repo", "clone", repo, f"/workspace/{name}"
            ]
        elif platform == "gitlab":
            glab_creds = os.path.expanduser(f"~/.config/glab-{account}")
            projects_dir = os.path.join(PROJECTS_BASE, account)
            cmd = [
                _DOCKER, "run", "--rm",
                "-v", f"{glab_creds}:/root/.config/glab-cli:ro",
                "-v", f"{projects_dir}:/workspace",
                "claude-base",
                "glab", "repo", "clone", repo, f"/workspace/{name}"
            ]
        else:  # bitbucket
            username, password = parse_git_credentials(account)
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

# ─── Chat / Conversation helpers ──────────────────────────────────────────────

def _build_chat_env(account: str) -> dict:
    """Build environment dict routing Claude and gh to the correct account credentials."""
    env = os.environ.copy()
    home = os.path.expanduser("~")
    extra_paths = [
        os.path.join(home, ".npm-global", "bin"),
        os.path.join(home, ".local", "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    current_path = env.get("PATH", "")
    env["PATH"] = ":".join(p for p in extra_paths if p not in current_path.split(":")) \
                  + (":" + current_path if current_path else "")
    env["CLAUDE_CONFIG_DIR"] = os.path.join(home, f".claude-{account}")
    env["GH_CONFIG_DIR"]     = os.path.join(home, ".config", f"gh-{account}")
    return env

def get_conversation(conv_id: str) -> dict | None:
    path = os.path.join(CONVERSATIONS_DIR, f"{conv_id}.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None

def save_conversation(conv: dict) -> None:
    os.makedirs(CONVERSATIONS_DIR, exist_ok=True)
    path = os.path.join(CONVERSATIONS_DIR, f"{conv['id']}.json")
    with open(path, "w") as f:
        json.dump(conv, f, indent=2)

def get_all_conversations() -> list[dict]:
    os.makedirs(CONVERSATIONS_DIR, exist_ok=True)
    convs = []
    for path in glob.glob(os.path.join(CONVERSATIONS_DIR, "*.json")):
        try:
            with open(path) as f:
                conv = json.load(f)
            # Omit messages from list view for efficiency
            convs.append({k: v for k, v in conv.items() if k != "messages"})
        except (json.JSONDecodeError, IOError):
            continue
    convs.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
    return convs

# ─── Chat routes ──────────────────────────────────────────────────────────────

@app.route("/chat")
def chat_page():
    return render_template("chat.html")

@app.route("/api/conversations")
def api_conversations_list():
    return jsonify(get_all_conversations())

@app.route("/api/conversations", methods=["POST"])
def api_conversation_create():
    body    = request.get_json(force=True)
    account = body.get("account", "personal")
    project = body.get("project", "")   # project name, not full path
    # Resolve full path server-side so the client never needs to know PROJECTS_BASE
    project_dir = os.path.join(PROJECTS_BASE, account, project) if project else ""
    now  = datetime.now().isoformat()
    conv = {
        "id":          generate_job_id(),
        "title":       body.get("title", "New Chat"),
        "model":       body.get("model", "deepseek-coder:6.7b"),
        "account":     account,
        "project_dir": project_dir,
        "messages":    [],
        "created_at":  now,
        "updated_at":  now,
    }
    save_conversation(conv)
    return jsonify(conv)

@app.route("/api/conversations/<conv_id>")
def api_conversation_get(conv_id):
    conv = get_conversation(conv_id)
    if not conv:
        return jsonify({"error": "Not found"}), 404
    return jsonify(conv)

@app.route("/api/conversations/<conv_id>", methods=["DELETE"])
def api_conversation_delete(conv_id):
    path = os.path.join(CONVERSATIONS_DIR, f"{conv_id}.json")
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    return jsonify({"ok": True})

@app.route("/api/conversations/<conv_id>/title", methods=["PATCH"])
def api_conversation_rename(conv_id):
    conv = get_conversation(conv_id)
    if not conv:
        return jsonify({"error": "Not found"}), 404
    body = request.get_json(force=True)
    conv["title"] = body.get("title", conv["title"])
    save_conversation(conv)
    return jsonify({"ok": True})

MAX_TOOL_ROUNDS = 10

def _build_tool_system_prompt(project_dir: str) -> str:
    """Build a system prompt that describes available tools and project context."""
    parts = [
        "You are a helpful AI coding assistant. You have access to tools that let you "
        "read files, write files, edit code, run commands, search code, and manage git. "
        "Use these tools to actively help the user — don't just give instructions, "
        "take action. Read files before editing them. Verify changes work when possible.",
    ]
    if project_dir and os.path.isdir(project_dir):
        parts.append(f"\nYou are working in the project at: {project_dir}")
        claude_md = os.path.join(project_dir, "CLAUDE.md")
        if os.path.exists(claude_md):
            try:
                content = open(claude_md).read()[:3000]
                parts.append(f"\nProject context (CLAUDE.md):\n{content}")
            except IOError:
                pass
    return "\n".join(parts)


def _ollama_tool_loop(model: str, messages: list[dict],
                      project_dir: str, assistant_tokens: list[str]):
    """
    Generator: agentic tool-calling loop for Ollama models.

    Yields SSE-formatted strings with tool_call, tool_result, token, and done events.
    Appends final text to assistant_tokens list.
    """
    system_content = _build_tool_system_prompt(project_dir)
    ollama_messages = [{"role": "system", "content": system_content}]
    for msg in messages:
        ollama_messages.append({"role": msg["role"], "content": msg["content"]})

    prev_calls = set()  # track (name, args_json) to detect duplicates

    for _round in range(MAX_TOOL_ROUNDS):
        # Non-streaming call with tools to detect tool_calls
        try:
            req_data = json.dumps({
                "model": model, "messages": ollama_messages,
                "stream": False, "tools": TOOL_DEFS,
            }).encode()
            req = urllib.request.Request(
                f"{OLLAMA_BASE}/api/chat",
                data=req_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                response = json.loads(resp.read())
        except Exception as e:
            err = f"[Ollama error: {e}]"
            assistant_tokens.append(err)
            yield f"data: {json.dumps({'token': err})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
            return

        msg = response.get("message", {})
        tool_calls = msg.get("tool_calls")

        if not tool_calls:
            break

        # Add assistant message with tool calls to conversation
        ollama_messages.append(msg)

        for tc in tool_calls:
            func = tc.get("function", {})
            tool_name = func.get("name", "unknown")
            tool_args = func.get("arguments", {})

            # Detect duplicate calls to prevent infinite loops
            call_key = (tool_name, json.dumps(tool_args, sort_keys=True))
            if call_key in prev_calls:
                # Break out of tool loop on duplicate
                break
            prev_calls.add(call_key)

            # Notify frontend of tool call
            yield f"data: {json.dumps({'tool_call': {'name': tool_name, 'args': tool_args}})}\n\n"

            # Execute tool scoped to project directory
            result = execute_tool(tool_name, tool_args, project_dir)

            # Notify frontend of result (truncated for display)
            summary = result[:500] + "..." if len(result) > 500 else result
            yield f"data: {json.dumps({'tool_result': {'name': tool_name, 'result': summary}})}\n\n"

            # Add tool result to conversation for the model
            ollama_messages.append({"role": "tool", "content": result})
        else:
            # Inner for-loop completed without break — continue outer loop
            continue
        # Inner for-loop broke (duplicate detected) — break outer loop too
        break

    # Final streaming response (no tools)
    try:
        req_data = json.dumps({
            "model": model, "messages": ollama_messages, "stream": True,
        }).encode()
        req = urllib.request.Request(
            f"{OLLAMA_BASE}/api/chat",
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            for raw_line in resp:
                raw_line = raw_line.decode().strip()
                if not raw_line:
                    continue
                try:
                    data = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                token = data.get("message", {}).get("content", "")
                if token:
                    assistant_tokens.append(token)
                    yield f"data: {json.dumps({'token': token})}\n\n"
                if data.get("done"):
                    break
    except Exception as e:
        err = f"[Ollama error: {e}]"
        assistant_tokens.append(err)
        yield f"data: {json.dumps({'token': err})}\n\n"


@app.route("/api/conversations/<conv_id>/message", methods=["POST"])
def api_conversation_message(conv_id):
    conv = get_conversation(conv_id)
    if not conv:
        return jsonify({"error": "Not found"}), 404

    body         = request.get_json(force=True)
    user_content = (body.get("content") or "").strip()
    if not user_content:
        return jsonify({"error": "Empty message"}), 400

    now = datetime.now().isoformat()
    conv["messages"].append({"role": "user", "content": user_content, "timestamp": now})
    # Auto-title: use first user message if title is still default
    if conv["title"] == "New Chat" and len(conv["messages"]) == 1:
        conv["title"] = user_content[:60] + ("…" if len(user_content) > 60 else "")
    conv["updated_at"] = now
    save_conversation(conv)

    model       = conv["model"]
    account     = conv["account"]
    project_dir = conv.get("project_dir", "")
    messages    = conv["messages"]

    def generate():
        assistant_tokens = []

        if model == "claude":
            # ── Claude Code CLI ──────────────────────────────────────────
            system_parts = ["You are a helpful AI assistant for software development."]
            if project_dir and os.path.isdir(project_dir):
                system_parts.append(f"You are helping with the project at: {project_dir}")
                claude_md = os.path.join(project_dir, "CLAUDE.md")
                if os.path.exists(claude_md):
                    try:
                        content = open(claude_md).read()[:3000]
                        system_parts.append(f"Project context (CLAUDE.md):\n{content}")
                    except IOError:
                        pass

            history_lines = []
            for msg in messages[:-1]:   # all but the latest user message
                role = "User" if msg["role"] == "user" else "Assistant"
                history_lines.append(f"{role}: {msg['content']}")

            prompt = "\n".join(system_parts)
            if history_lines:
                prompt += "\n\nConversation so far:\n" + "\n\n".join(history_lines)
            prompt += f"\n\nUser: {user_content}\n\nAssistant:"

            env = _build_chat_env(account)
            cwd = project_dir if project_dir and os.path.isdir(project_dir) \
                  else os.path.expanduser("~")
            proc = subprocess.Popen(
                [_CLAUDE, "--dangerously-skip-permissions", "--print", "-p", prompt],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, bufsize=1, env=env, cwd=cwd,
            )
            yield from _stream_claude_sse(proc, token_sink=assistant_tokens,
                                          emit_done=False)

        elif _is_tool_capable(model):
            # ── Ollama with tool calling ─────────────────────────────────
            yield from _ollama_tool_loop(model, messages, project_dir,
                                         assistant_tokens)

        else:
            # ── Ollama plain chat (no tool support) ──────────────────────
            ollama_messages = []
            system_content  = "You are a helpful AI assistant for software development."
            if project_dir and os.path.isdir(project_dir):
                system_content += f"\nYou are helping with the project at: {project_dir}"
                claude_md = os.path.join(project_dir, "CLAUDE.md")
                if os.path.exists(claude_md):
                    try:
                        content = open(claude_md).read()[:3000]
                        system_content += f"\n\nProject context (CLAUDE.md):\n{content}"
                    except IOError:
                        pass
            ollama_messages.append({"role": "system", "content": system_content})
            for msg in messages:
                ollama_messages.append({"role": msg["role"], "content": msg["content"]})

            try:
                req_data = json.dumps({
                    "model": model, "messages": ollama_messages, "stream": True
                }).encode()
                req = urllib.request.Request(
                    f"{OLLAMA_BASE}/api/chat",
                    data=req_data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=300) as resp:
                    for raw_line in resp:
                        raw_line = raw_line.decode().strip()
                        if not raw_line:
                            continue
                        try:
                            data = json.loads(raw_line)
                        except json.JSONDecodeError:
                            continue
                        token = data.get("message", {}).get("content", "")
                        if token:
                            assistant_tokens.append(token)
                            yield f"data: {json.dumps({'token': token})}\n\n"
                        if data.get("done"):
                            break
            except Exception as e:
                err_token = f"[Ollama error: {e}]"
                assistant_tokens.append(err_token)
                yield f"data: {json.dumps({'token': err_token})}\n\n"

        # Save completed assistant message
        assistant_content = "".join(assistant_tokens)
        now2 = datetime.now().isoformat()
        conv["messages"].append({"role": "assistant", "content": assistant_content, "timestamp": now2})
        conv["updated_at"] = now2
        save_conversation(conv)

        yield f"data: {json.dumps({'done': True})}\n\n"

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ─── PR Review routes ────────────────────────────────────────────────────────

@app.route("/reviews")
def reviews_page():
    return render_template("reviews.html")


def _run_gh(account: str, project_dir: str, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    """Run the gh CLI with account-scoped credentials."""
    env = _build_chat_env(account)
    return subprocess.run(
        [_GH] + args,
        capture_output=True, text=True, timeout=timeout,
        cwd=project_dir, env=env,
    )


@app.route("/api/prs/<account>/<project>")
def api_prs_list(account: str, project: str):
    """List open PRs for a project."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404
    platform = detect_platform(account)
    try:
        if platform == "github":
            result = _run_gh(account, project_dir, [
                "pr", "list", "--state", "open", "--json",
                "number,title,author,createdAt,headRefName,additions,deletions,changedFiles",
                "--limit", "50",
            ])
        elif platform == "gitlab":
            env = _build_chat_env(account)
            result = subprocess.run(
                [_GLAB, "mr", "list", "--state", "opened", "-F", "json"],
                capture_output=True, text=True, timeout=30,
                cwd=project_dir, env=env,
            )
        else:
            return jsonify({"error": "PR listing not supported for Bitbucket"}), 400
        if result.returncode != 0:
            return jsonify({"error": result.stderr.strip() or f"exit code {result.returncode}"}), 500
        return jsonify(json.loads(result.stdout))
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out fetching PRs"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/prs/<account>/<project>/<int:number>")
def api_pr_detail(account: str, project: str, number: int):
    """Get PR details and diff."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404
    try:
        detail_result = _run_gh(account, project_dir, [
            "pr", "view", str(number), "--json",
            "number,title,body,author,state,createdAt,headRefName,baseRefName,"
            "additions,deletions,changedFiles,reviewDecision,comments",
        ])
        if detail_result.returncode != 0:
            return jsonify({"error": detail_result.stderr.strip()}), 500
        detail = json.loads(detail_result.stdout)

        diff_result = _run_gh(account, project_dir, [
            "pr", "diff", str(number),
        ], timeout=60)
        detail["diff"] = diff_result.stdout if diff_result.returncode == 0 else ""

        return jsonify(detail)
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out fetching PR"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/prs/<account>/<project>/<int:number>/review", methods=["POST"])
def api_pr_review(account: str, project: str, number: int):
    """Run Claude to review a PR. Streams the review via SSE."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404

    body = request.get_json(force=True)
    pr_title = body.get("title", "")
    pr_body  = body.get("body", "")
    pr_diff  = body.get("diff", "")
    custom_instructions = body.get("instructions", "").strip()

    # Read project CLAUDE.md for context
    project_context = ""
    claude_md = os.path.join(project_dir, "CLAUDE.md")
    if os.path.exists(claude_md):
        try:
            project_context = open(claude_md).read()[:3000]
        except IOError:
            pass

    prompt_parts = [
        "You are a senior software engineer providing a second-layer review of a pull request.",
        "The code has already been written and reviewed once. Your job is to catch real problems",
        "that could break the application, compromise security, or cause data loss.",
        "",
        "Focus ONLY on:",
        "- Bugs, logic errors, and incorrect behavior",
        "- Security vulnerabilities (injection, auth issues, exposed secrets)",
        "- Data integrity problems (missing constraints, race conditions)",
        "- Runtime errors (missing imports, wrong types, null references)",
        "- Deployment blockers (misconfiguration, missing migrations)",
        "",
        "Do NOT comment on:",
        "- Code style, naming, or formatting preferences",
        "- Missing features or nice-to-haves that aren't in the PR's scope",
        "- Unused imports, missing trailing newlines, or other lint-level issues",
        "- How you would have written it differently",
        "- Test coverage unless there is a specific untested bug",
        "",
        "Be concise. Reference file names and line numbers from the diff.",
        "If the code has no real problems, say so briefly — don't invent issues.",
    ]

    if project_context:
        prompt_parts += ["", "## Project Context (CLAUDE.md)", project_context]

    if custom_instructions:
        prompt_parts += ["", "## Additional Review Instructions", custom_instructions]

    prompt_parts += [
        "",
        f"## PR #{number}: {pr_title}",
    ]
    if pr_body:
        prompt_parts += ["", "### Description", pr_body]
    prompt_parts += ["", "### Diff", pr_diff[:100000]]

    prompt = "\n".join(prompt_parts)

    def generate():
        env = _build_chat_env(account)
        cwd = project_dir if os.path.isdir(project_dir) else os.path.expanduser("~")
        proc = subprocess.Popen(
            [_CLAUDE, "--dangerously-skip-permissions", "--print", "-p", prompt],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env, cwd=cwd,
        )
        yield from _stream_claude_sse(proc)

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/prs/<account>/<project>/<int:number>/submit", methods=["POST"])
def api_pr_submit_review(account: str, project: str, number: int):
    """Post a review comment to a PR."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404

    body = request.get_json(force=True)
    comment  = (body.get("comment") or "").strip()
    event    = body.get("event", "COMMENT")  # COMMENT, APPROVE, REQUEST_CHANGES

    if not comment:
        return jsonify({"error": "Comment is required"}), 400

    platform = detect_platform(account)
    try:
        if platform == "github":
            if event == "COMMENT":
                # Plain comment — always works, even on own PRs
                result = _run_gh(account, project_dir, [
                    "pr", "comment", str(number), "--body", comment,
                ], timeout=30)
            else:
                flag = {"APPROVE": "--approve", "REQUEST_CHANGES": "--request-changes"}[event]
                result = _run_gh(account, project_dir, [
                    "pr", "review", str(number), flag, "--body", comment,
                ], timeout=30)
                # Fall back to plain comment if review fails (e.g. own PR)
                if result.returncode != 0 and "own pull request" in result.stderr:
                    result = _run_gh(account, project_dir, [
                        "pr", "comment", str(number), "--body", comment,
                    ], timeout=30)
        elif platform == "gitlab":
            env = _build_chat_env(account)
            result = subprocess.run(
                [_GLAB, "mr", "note", str(number), "-m", comment],
                capture_output=True, text=True, timeout=30,
                cwd=project_dir, env=env,
            )
        else:
            return jsonify({"error": "Review submission not supported for Bitbucket"}), 400

        if result.returncode != 0:
            return jsonify({"error": result.stderr.strip() or f"exit code {result.returncode}"}), 500
        return jsonify({"ok": True})
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out submitting review"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/prs/<account>/<project>/<int:number>/merge", methods=["POST"])
def api_pr_merge(account: str, project: str, number: int):
    """Approve and merge a PR."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404

    body = request.get_json(force=True)
    comment     = (body.get("comment") or "").strip()
    method      = body.get("method", "merge")  # merge, squash, rebase
    delete_branch = body.get("delete_branch", True)

    platform = detect_platform(account)
    try:
        if platform == "github":
            # Try to approve; if it fails (e.g. own PR), leave a comment instead
            if comment:
                approve_result = _run_gh(account, project_dir, [
                    "pr", "review", str(number), "--approve", "--body", comment,
                ], timeout=30)
                if approve_result.returncode != 0:
                    # Can't approve own PR — fall back to a plain comment
                    _run_gh(account, project_dir, [
                        "pr", "comment", str(number), "--body", comment,
                    ], timeout=30)
            else:
                # Try a no-body approve; ignore failure (own-PR case)
                _run_gh(account, project_dir, [
                    "pr", "review", str(number), "--approve",
                ], timeout=30)

            # Merge
            merge_args = ["pr", "merge", str(number), f"--{method}"]
            if delete_branch:
                merge_args.append("--delete-branch")
            merge_result = _run_gh(account, project_dir, merge_args, timeout=60)
            if merge_result.returncode != 0:
                return jsonify({"error": merge_result.stderr.strip() or f"exit code {merge_result.returncode}"}), 500

        elif platform == "gitlab":
            env = _build_chat_env(account)
            if comment:
                subprocess.run(
                    [_GLAB, "mr", "note", str(number), "-m", comment],
                    capture_output=True, text=True, timeout=30,
                    cwd=project_dir, env=env,
                )
            merge_args = [_GLAB, "mr", "merge", str(number), "-y"]
            if method == "squash":
                merge_args.append("--squash")
            if delete_branch:
                merge_args.append("--remove-source-branch")
            merge_result = subprocess.run(
                merge_args, capture_output=True, text=True, timeout=60,
                cwd=project_dir, env=env,
            )
            if merge_result.returncode != 0:
                return jsonify({"error": merge_result.stderr.strip() or f"exit code {merge_result.returncode}"}), 500
        else:
            return jsonify({"error": "Merge not supported for Bitbucket"}), 400

        return jsonify({"ok": True})
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out merging PR"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/prs/<account>/<project>/<int:number>/fix", methods=["POST"])
def api_pr_fix(account: str, project: str, number: int):
    """Have Claude address review comments on a PR branch. Streams output via SSE."""
    project_dir = os.path.join(PROJECTS_BASE, account, project)
    if not os.path.isdir(project_dir):
        return jsonify({"error": "Project not found"}), 404

    body = request.get_json(force=True)
    comments     = body.get("comments", [])       # [{file, comment}]
    review_text  = (body.get("review_text") or "").strip()  # free-form review
    pr_title     = body.get("title", "")

    if not comments and not review_text:
        return jsonify({"error": "No feedback to address"}), 400

    # Read project CLAUDE.md for context
    project_context = ""
    claude_md = os.path.join(project_dir, "CLAUDE.md")
    if os.path.exists(claude_md):
        try:
            project_context = open(claude_md).read()[:3000]
        except IOError:
            pass

    prompt_parts = [
        "You are a senior software engineer. A reviewer has left feedback on a pull request.",
        "Your job is to address ALL feedback by making the necessary code changes.",
        "",
        f"## PR: {pr_title}",
    ]
    if review_text:
        prompt_parts += ["", "## Review Feedback", review_text]
    if comments:
        comment_lines = []
        for c in comments:
            comment_lines.append(f"**{c.get('file', 'general')}**: {c.get('comment', '')}")
        prompt_parts += ["", "## File-specific Comments", *comment_lines]
    if project_context:
        prompt_parts += ["", "## Project Context (CLAUDE.md)", project_context]
    prompt_parts += [
        "",
        "Address each piece of feedback by editing the relevant files. Then commit and push your changes.",
        'Use a commit message starting with "fix: address review comments".',
    ]

    prompt = "\n".join(prompt_parts)

    def generate():
        env = _build_chat_env(account)
        # Checkout the PR branch first
        try:
            checkout_result = _run_gh(account, project_dir, [
                "pr", "checkout", str(number),
            ], timeout=60)
        except subprocess.TimeoutExpired:
            yield f"data: {json.dumps({'token': '[Failed to checkout PR branch: timed out]'})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
            return
        if checkout_result.returncode != 0:
            err = checkout_result.stderr.strip()
            yield f"data: {json.dumps({'token': f'[Failed to checkout PR branch: {err}]'})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
            return

        msg = "Checked out PR branch. Running Claude...\n\n"
        yield f"data: {json.dumps({'token': msg})}\n\n"

        proc = subprocess.Popen(
            [_CLAUDE, "--dangerously-skip-permissions", "--print", "-p", prompt],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, env=env, cwd=project_dir,
        )
        yield from _stream_claude_sse(proc)

    return Response(stream_with_context(generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _review_path(account: str, project: str, number: int) -> str:
    return os.path.join(REVIEWS_DIR, account, project, f"{number}.json")


@app.route("/api/prs/<account>/<project>/<int:number>/review-data")
def api_pr_review_data_get(account: str, project: str, number: int):
    """Return saved review data for a PR, if any."""
    path = _review_path(account, project, number)
    if not os.path.exists(path):
        return jsonify(None)
    try:
        with open(path) as f:
            return jsonify(json.load(f))
    except (json.JSONDecodeError, IOError):
        return jsonify(None)


@app.route("/api/prs/<account>/<project>/<int:number>/review-data", methods=["PUT"])
def api_pr_review_data_put(account: str, project: str, number: int):
    """Save review data for a PR."""
    body = request.get_json(force=True)
    path = _review_path(account, project, number)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(body, f, indent=2)
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7842, debug=False, threaded=True)
