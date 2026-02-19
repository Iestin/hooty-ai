#!/usr/bin/env python3
"""
Code Conductor Web UI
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

CONDUCTOR_PATH = os.path.expanduser("~/code-conductor/orchestrator.py")
PROJECTS_BASE = os.path.expanduser("~/projects")
RUNS_DIR = os.path.expanduser("~/code-conductor/runs")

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

    cmd = [os.path.expanduser("~/code-conductor/.venv/bin/python"), CONDUCTOR_PATH,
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

    # Build shell command: run code-conductor, capture exit code, write sentinel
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
        subprocess.run(["git", "config", "user.name", "CodeConductor"], cwd=project_dir)
        subprocess.run(["git", "config", "user.email", "code-conductor@ai-server.local"], cwd=project_dir)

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
