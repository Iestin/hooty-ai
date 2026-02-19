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
    print("  Run: ~/code-conductor/.venv/bin/pip install httpx")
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


def resolve_github_task(project_dir: Path, account: str, repo: Optional[str] = None) -> TaskSource:
    """
    Fetch the next open GitHub issue and mark it in progress.
    Requires gh CLI authenticated and a cloned repo in project_dir.
    """
    log("Fetching next GitHub issue...", BLUE)

    gh_creds = Path.home() / f".config/gh-{account}"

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
        task = resolve_github_task(project_dir, args.account, repo=args.repo)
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