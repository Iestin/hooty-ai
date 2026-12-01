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
    --account       Account name (default: personal); must match ~/.claude-<name> credentials
    --dry-run       Plan and show subtasks without executing agents or committing
    --no-pr         Skip PR creation (commit only)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# Resolve binary paths at startup — works in minimal PATH environments (LaunchAgent, etc.)
def _find_bin(name, *fallbacks):
    return shutil.which(name) or next((p for p in fallbacks if os.path.isfile(p)), name)

DOCKER = _find_bin("docker", "/usr/local/bin/docker", "/usr/bin/docker", "/opt/homebrew/bin/docker")

try:
    import httpx
except ImportError:
    print("ERROR: httpx is required.")
    print("  Run: ~/code-conductor/.venv/bin/pip install httpx")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE", "http://localhost:11434")
CLAUDE_TIMEOUT = 600   # seconds to wait for a Claude Code subprocess
AGENT_TIMEOUT  = 180   # seconds to wait for a single Ollama agent
MAX_RETRIES    = 1     # how many times to retry a broken agent response

CONTEXT_FILE   = Path.home() / "code-conductor" / "prompt_context.json"
RUN_CONFIG_FILE = Path.home() / "code-conductor" / "run_config.json"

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


def load_prompt_context() -> dict:
    """Load customised prompt sections from disk, falling back to defaults."""
    if CONTEXT_FILE.exists():
        try:
            data = json.loads(CONTEXT_FILE.read_text())
            return {
                "agent_quality_requirements": data.get(
                    "agent_quality_requirements", DEFAULT_AGENT_QUALITY_REQUIREMENTS
                ),
                "review_instructions": data.get(
                    "review_instructions", DEFAULT_REVIEW_INSTRUCTIONS
                ),
            }
        except Exception:
            pass
    return {
        "agent_quality_requirements": DEFAULT_AGENT_QUALITY_REQUIREMENTS,
        "review_instructions": DEFAULT_REVIEW_INSTRUCTIONS,
    }

def load_run_config() -> dict:
    """Load persisted run settings, returning empty dict if file missing or invalid."""
    if RUN_CONFIG_FILE.exists():
        try:
            return json.loads(RUN_CONFIG_FILE.read_text())
        except Exception:
            pass
    return {}

def save_run_config(args) -> None:
    """Persist run settings for the next invocation."""
    config = {
        "model":         args.model,
        "senior_model":  args.senior_model,
        "agents":        args.agents,
        "agent_timeout": args.agent_timeout,
        "no_pr":         args.no_pr,
        "no_claude":     args.no_claude,
        "account":       args.account,
    }
    try:
        RUN_CONFIG_FILE.write_text(json.dumps(config, indent=2))
    except Exception as e:
        log(f"  ⚠ Could not save run config: {e}", YELLOW)

# ── IMPORTANT: Claude Code CLI flags ──
# These flags MUST match your installed version of Claude Code.
# Run `claude --help` to verify. Update these if the flags differ.
CLAUDE_CMD     = _find_bin("claude",
                    "/usr/local/bin/claude",
                    "/opt/homebrew/bin/claude",
                    os.path.expanduser("~/.npm-global/bin/claude"),
                    os.path.expanduser("~/.local/bin/claude"),
                )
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
    Clone the repo into project_dir if it isn't already a git repo.
    repo format: "owner/repo-name"
    Does nothing if project_dir already contains a .git directory.
    Platform-aware: uses gh (GitHub), glab (GitLab), or git (Bitbucket).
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
    platform = detect_platform(account)
    project_dir.parent.mkdir(parents=True, exist_ok=True)

    log(f"  Cloning {repo} → {project_dir} ...", BLUE)

    if platform == "github":
        cmd = ["gh", "repo", "clone", repo, str(project_dir)]
    elif platform == "gitlab":
        cmd = ["glab", "repo", "clone", repo, str(project_dir)]
    else:  # bitbucket — rely on git credential store configured on host
        cmd = ["git", "clone", f"https://bitbucket.org/{repo}.git", str(project_dir)]

    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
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
        if not path_str.strip():
            log("ERROR: --source file: requires a file path (e.g. file:tasks.md)", RED)
            sys.exit(1)
        task_file = Path(path_str) if Path(path_str).is_absolute() else project_dir / path_str
        if task_file.is_dir():
            log(f"ERROR: {task_file} is a directory, not a file. Provide a path to a .md or .txt file.", RED)
            sys.exit(1)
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


def _normalize_issue(raw: dict, platform: str) -> dict:
    """Normalize issue JSON from gh or glab into a common schema."""
    if platform == "gitlab":
        return {
            "number": raw.get("iid", raw.get("number")),
            "title":  raw.get("title", ""),
            "body":   raw.get("description", ""),
            "url":    raw.get("web_url", raw.get("url", "")),
        }
    return {
        "number": raw.get("number"),
        "title":  raw.get("title", ""),
        "body":   raw.get("body", "") or "",
        "url":    raw.get("url", ""),
    }


def _mark_issue_in_progress(account: str, project_dir: Path, number: int) -> None:
    """Add in-progress label and comment to an issue (GitHub or GitLab)."""
    platform = detect_platform(account)
    msg = "🤖 Code Conductor picked up this issue. Work in progress."

    if platform == "github":
        _docker_run(account, project_dir,
            "gh label create in-progress --description 'Work in progress' --color FBCA04 2>/dev/null || true")
        _docker_run(account, project_dir,
            f"gh issue edit {number} --add-label in-progress")
        _docker_run(account, project_dir,
            f"gh issue comment {number} --body {shlex.quote(msg)}")
    elif platform == "gitlab":
        _docker_run(account, project_dir,
            "glab label create in-progress --description 'Work in progress' --color FBCA04 2>/dev/null || true")
        _docker_run(account, project_dir,
            f"glab issue update {number} --label in-progress")
        _docker_run(account, project_dir,
            f"glab issue note create {number} --message {shlex.quote(msg)}")
    # Bitbucket: no issue CLI support — skip silently


def _close_issue(account: str, project_dir: Path, number: int, branch_name: str) -> None:
    """Close an issue and remove the in-progress label (GitHub or GitLab)."""
    platform = detect_platform(account)
    msg = f"🤖 Code Conductor completed work on this issue. Branch: `{branch_name}`"

    if platform == "github":
        _docker_run(account, project_dir,
            f"gh issue comment {number} --body {shlex.quote(msg)}")
        _docker_run(account, project_dir,
            f"gh issue edit {number} --remove-label in-progress 2>/dev/null || true")
        _docker_run(account, project_dir,
            f"gh issue close {number}")
    elif platform == "gitlab":
        _docker_run(account, project_dir,
            f"glab issue note create {number} --message {shlex.quote(msg)}")
        _docker_run(account, project_dir,
            f"glab issue close {number}")
    # Bitbucket: no issue CLI support — skip silently


def resolve_github_task(project_dir: Path, account: str, repo: Optional[str] = None, issue_number: Optional[int] = None) -> TaskSource:
    """
    Fetch a GitHub/GitLab issue and mark it in progress.
    If issue_number is given, fetch that specific issue; otherwise fetch the next open one.
    Platform-aware: works with GitHub (gh) and GitLab (glab).
    Requires credentials configured and a cloned repo in project_dir.
    """
    platform = detect_platform(account)

    if platform == "bitbucket":
        log("ERROR: Bitbucket issue tracking is not supported via CLI.", RED)
        log("  Use --source prompt:\"...\" or --source file:path instead.", YELLOW)
        sys.exit(1)

    if issue_number is not None:
        log(f"Fetching {platform.capitalize()} issue #{issue_number}...", BLUE)
        issue = _fetch_issue_details(account, project_dir, issue_number)
    else:
        log(f"Fetching next {platform.capitalize()} issue...", BLUE)

        if platform == "github":
            fetch_cmd = "gh issue list --state open --limit 1 --json number,title,body,url --jq '.[0]'"
        else:  # gitlab
            # glab outputs a JSON array; we grab the first element via python
            fetch_cmd = ("glab issue list --state opened --per-page 1 --output json "
                         "| python3 -c \"import json,sys; d=json.load(sys.stdin); print(json.dumps(d[0] if d else {}))\"")

        result = _docker_run(account, project_dir, fetch_cmd)
        if result.returncode != 0 or not result.stdout.strip() or result.stdout.strip() in ("{}", "null"):
            log(f"ERROR: Could not fetch {platform.capitalize()} issues.", RED)
            log(result.stderr, YELLOW)
            sys.exit(1)

        try:
            raw = json.loads(result.stdout.strip())
            issue = _normalize_issue(raw, platform)
        except (json.JSONDecodeError, KeyError):
            log("ERROR: Could not parse issue response.", RED)
            sys.exit(1)

    number = issue["number"]
    title  = issue["title"]
    body   = issue["body"]
    url    = issue["url"]

    description = f"# {title}\n\n{body}".strip()
    log(f"Picked up issue #{number}: {title}", GREEN)
    log(f"  {url}", BLUE)

    _mark_issue_in_progress(account, project_dir, number)

    return TaskSource(
        kind="github",
        description=description,
        github_issue_number=number,
        github_issue_url=url,
    )


def _normalize_title(title: str) -> str:
    """Normalize a title for fuzzy duplicate detection."""
    import string
    s = title.lower().translate(str.maketrans('', '', string.punctuation))
    return ' '.join(s.split())


def _create_or_update_issues(
    issues: list[dict],
    account: str,
    project_dir: Path,
    label: str,
) -> list[int]:
    """
    Create (or update if duplicate) a list of issues on GitHub or GitLab.
    Returns the list of issue numbers in the order processed.
    Platform-aware: uses gh (GitHub) or glab (GitLab).
    """
    platform = detect_platform(account)

    # Ensure the tracking label exists
    if platform == "github":
        _docker_run(account, project_dir,
            f"gh label create {shlex.quote(label)} --description 'Created by Code Conductor' --color 0366d6 2>/dev/null || true")
        list_cmd = f"gh issue list --label {shlex.quote(label)} --state all --json number,title,state"
    elif platform == "gitlab":
        _docker_run(account, project_dir,
            f"glab label create {shlex.quote(label)} --description 'Created by Code Conductor' --color 0366d6 2>/dev/null || true")
        list_cmd = (f"glab issue list --label {shlex.quote(label)} --output json "
                    "| python3 -c \"import json,sys; d=json.load(sys.stdin); "
                    "print(json.dumps([{'number': i.get('iid'), 'title': i.get('title'), 'state': i.get('state','opened')} for i in d]))\"")
    else:
        log("  ℹ Bitbucket issue management is not supported — skipping issue creation.", YELLOW)
        return []

    # Fetch existing issues to avoid duplicates
    existing_result = _docker_run(account, project_dir, list_cmd)
    existing_issues: dict[str, dict] = {}
    existing_normalized: dict[str, str] = {}
    if existing_result.returncode == 0 and existing_result.stdout.strip():
        try:
            for ex in json.loads(existing_result.stdout.strip()):
                t = ex.get("title", "")
                existing_issues[t] = {"number": ex["number"], "state": ex.get("state", "")}
                existing_normalized[_normalize_title(t)] = t
        except (json.JSONDecodeError, KeyError):
            pass

    created_numbers: list[int] = []

    for i, issue in enumerate(issues, 1):
        title = issue.get("title", f"Task {i}")
        body  = issue.get("body", issue.get("description", ""))
        norm  = _normalize_title(title)

        matched = existing_issues.get(title) or existing_issues.get(existing_normalized.get(norm, ""))

        if matched:
            n = matched["number"]
            if platform == "github":
                r = _docker_run(account, project_dir,
                    f"gh issue edit {n} --body {shlex.quote(body)}")
            else:
                r = _docker_run(account, project_dir,
                    f"glab issue update {n} --description {shlex.quote(body)}")
            if r.returncode == 0:
                created_numbers.append(n)
                log(f"  ✓ Updated issue #{n}: {title}", GREEN)
            else:
                log(f"  ✗ Failed to update issue #{n}: {title}", RED)
        else:
            if platform == "github":
                r = _docker_run(account, project_dir,
                    f"gh issue create --title {shlex.quote(title)} --body {shlex.quote(body)} --label {shlex.quote(label)}")
                if r.returncode == 0:
                    issue_number = int(r.stdout.strip().split("/")[-1])
                    created_numbers.append(issue_number)
                    log(f"  ✓ Created issue #{issue_number}: {title}", GREEN)
                else:
                    log(f"  ✗ Failed to create issue: {title}", RED)
                    log(f"    {r.stderr.strip()}", YELLOW)
            else:  # gitlab
                r = _docker_run(account, project_dir,
                    f"glab issue create --title {shlex.quote(title)} --description {shlex.quote(body)} --label {shlex.quote(label)} --output json")
                if r.returncode == 0:
                    try:
                        issue_number = json.loads(r.stdout.strip()).get("iid")
                        created_numbers.append(issue_number)
                        log(f"  ✓ Created issue #{issue_number}: {title}", GREEN)
                    except (json.JSONDecodeError, TypeError):
                        log(f"  ✗ Could not parse issue number for: {title}", RED)
                else:
                    log(f"  ✗ Failed to create issue: {title}", RED)
                    log(f"    {r.stderr.strip()}", YELLOW)

    return created_numbers


def _fetch_issue_details(account: str, project_dir: Path, number: int) -> dict:
    """Fetch a single issue's title, body, and url. Returns normalized dict."""
    platform = detect_platform(account)
    if platform == "github":
        r = _docker_run(account, project_dir,
            f"gh issue view {number} --json number,title,body,url")
    else:
        r = _docker_run(account, project_dir,
            f"glab issue view {number} --output json")
    if r.returncode != 0:
        log(f"ERROR: Could not fetch issue #{number}.", RED)
        sys.exit(1)
    return _normalize_issue(json.loads(r.stdout.strip()), platform)


def create_github_issues_from_prompt(prompt: str, project_dir: Path, account: str) -> TaskSource:
    """
    Use Claude to break a prompt into issues, create them on GitHub or GitLab,
    then return the first issue as a TaskSource.
    """
    platform = detect_platform(account)
    log(f"Breaking prompt into {platform.capitalize()} issues via Claude...", BLUE)

    issue_plan_prompt = f"""Break this feature request into a list of issues.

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

    try:
        response = result.stdout.strip()
        if response.startswith("```"):
            response = "\n".join(l for l in response.split("\n") if not l.startswith("```"))
        issues = json.loads(response)
    except json.JSONDecodeError as e:
        log(f"ERROR: Could not parse issue list from Claude: {e}", RED)
        log(f"Raw response: {result.stdout[:500]}", YELLOW)
        sys.exit(1)

    if not isinstance(issues, list) or not issues:
        log("ERROR: Claude returned an empty or invalid issue list.", RED)
        sys.exit(1)

    log(f"  ✓ Claude generated {len(issues)} issues", GREEN)

    created_numbers = _create_or_update_issues(issues, account, project_dir, "code-conductor-generated")

    if not created_numbers:
        log("ERROR: No issues were created.", RED)
        sys.exit(1)

    log(f"\n✓ {len(created_numbers)} issue(s) created. Run individual issues to execute them.", GREEN)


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
    log(f"\n✓ {len(tasks)} task(s) written to tasks.md.", GREEN)


def create_both_from_prompt(prompt: str, project_dir: Path, account: str) -> TaskSource:
    """
    Use Claude to break a prompt into tasks, create issues on GitHub/GitLab AND
    write tasks.md, then return the first task as a TaskSource.
    """
    platform = detect_platform(account)
    log(f"Breaking prompt into tasks via Claude ({platform})...", BLUE)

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

    try:
        response = result.stdout.strip()
        if response.startswith("```"):
            response = "\n".join(l for l in response.split("\n") if not l.startswith("```"))
        tasks = json.loads(response)
    except json.JSONDecodeError as e:
        log(f"ERROR: Could not parse task list from Claude: {e}", RED)
        sys.exit(1)

    if not isinstance(tasks, list) or not tasks:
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
            body  = task.get("body", "")
            f.write(f"### {i}. {title}\n\n{body}\n\nStatus: ⬜ Not started\n\n---\n\n")
    log(f"  ✓ Wrote {tasks_file}", GREEN)

    # Create issues on GitHub / GitLab (skipped for Bitbucket)
    issue_numbers = _create_or_update_issues(tasks, account, project_dir, "code-conductor-generated")

    if issue_numbers:
        log(f"\n✓ {len(issue_numbers)} issue(s) created. Run individual issues to execute them.", GREEN)

# ── Environment / account helpers ────────────────────────────────────

def _build_env(account: str) -> dict:
    """
    Build an environment dict that routes Claude Code and gh/glab to the
    correct account's credential directory.

    Credential layout:
      ~/.claude-{account}/          — Claude Code config
      ~/.config/gh-{account}/       — GitHub CLI (gh) config
      ~/.config/glab-{account}/     — GitLab CLI (glab) config

    Strategy: Try CLAUDE_CONFIG_DIR first. If your version of Claude Code
    doesn't respect it, switch to the HOME-override fallback by uncommenting
    the relevant lines below.
    """
    env = os.environ.copy()
    home = Path.home()

    # Augment PATH so Node, npm-global, Homebrew, and local bins are reachable
    # even when launched from a minimal-PATH environment (LaunchAgent, systemd, etc.)
    extra_paths = [
        str(home / ".npm-global" / "bin"),
        str(home / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    current_path = env.get("PATH", "")
    env["PATH"] = ":".join(p for p in extra_paths if p not in current_path.split(":")) \
                  + (":" + current_path if current_path else "")

    env["CLAUDE_CONFIG_DIR"] = str(home / f".claude-{account}")
    env["GH_CONFIG_DIR"]     = str(home / ".config" / f"gh-{account}")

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


def detect_platform(account: str) -> str:
    """
    Return 'github', 'gitlab', or 'bitbucket' by inspecting credential directories.

    Detection order:
      1. ~/.config/gh-{account}/hosts.yml exists → GitHub (gh CLI)
      2. ~/.config/glab-{account}/config.yml exists → GitLab (glab CLI)
      3. Otherwise → Bitbucket (git credential store)
    """
    home = Path.home()
    if (home / ".config" / f"gh-{account}" / "hosts.yml").exists():
        return "github"
    if (home / ".config" / f"glab-{account}" / "config.yml").exists():
        return "gitlab"
    return "bitbucket"


def _docker_run(
    account: str,
    project_dir: Path,
    sh_cmd: str,
    *,
    capture: bool = True,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """
    Run a shell command in a claude-base Docker container with the correct
    credential directory mounted for the detected platform.

    Prepends the git safe.directory config to sh_cmd automatically.
    """
    platform = detect_platform(account)
    home = Path.home()

    if platform == "gitlab":
        creds_dir = home / ".config" / f"glab-{account}"
        mount_target = "/root/.config/glab-cli"
    else:
        creds_dir = home / ".config" / f"gh-{account}"
        mount_target = "/root/.config/gh"

    safe_git = "git config --global --add safe.directory /workspace && "
    return subprocess.run(
        [
            DOCKER, "run", "--rm",
            "-v", f"{creds_dir}:{mount_target}:ro",
            "-v", f"{project_dir}:/workspace",
            "-w", "/workspace",
            "claude-base",
            "sh", "-c", safe_git + sh_cmd,
        ],
        capture_output=capture, text=text,
    )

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
        return None
    except FileNotFoundError:
        log("ERROR: `claude` CLI not found. Is Claude Code installed?", RED)
        log("  Install: npm install -g @anthropic-ai/claude-code", YELLOW)
        log("  Verify:  claude --help", YELLOW)
        sys.exit(1)

    if result.returncode != 0:
        log(f"  ✗ {label} exited with code {result.returncode}", RED)
        if result.stderr:
            log(f"  stderr: {result.stderr[:500]}", YELLOW)
        if result.stdout:
            log(f"  stdout: {result.stdout[:500]}", YELLOW)
        return None

    output = result.stdout.strip()
    log(f"  ✓ {label} responded ({len(output)} chars)", GREEN)
    return output


def run_senior_model(prompt: str, model: str, timeout: int = 300) -> Optional[str]:
    """
    Call an Ollama model synchronously using stream=True.

    Streaming keeps the HTTP connection alive token-by-token, avoiding the
    'Stream disconnected' / RemoteProtocolError that occurs with stream=False
    on long responses from large models (e.g. deepseek-coder:33b).
    """
    log(f"  → Calling senior model ({model})...", BLUE)
    try:
        chunks: list[str] = []
        # Use a generous read timeout but normal connect timeout.
        # With streaming, the read timeout applies per-chunk, not to the full response.
        http_timeout = httpx.Timeout(connect=15.0, read=timeout, write=30.0, pool=5.0)
        with httpx.Client(timeout=http_timeout) as client:
            with client.stream(
                "POST",
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": model, "prompt": prompt, "stream": True},
            ) as resp:
                resp.raise_for_status()
                for raw_line in resp.iter_lines():
                    if not raw_line:
                        continue
                    try:
                        data = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    chunks.append(data.get("response", ""))
                    if data.get("done"):
                        break
        output = "".join(chunks).strip()
        log(f"  ✓ Senior model responded ({len(output)} chars)", GREEN)
        return output
    except httpx.TimeoutException:
        log(f"  ✗ Senior model timed out after {timeout}s", RED)
        return None
    except Exception as e:
        log(f"  ✗ Senior model error: {e}", RED)
        return None


def senior_review(
    task: "TaskSource",
    plan: "Plan",
    completed_subtasks: list,
    project_dir: Path,
    model: str,
    agent_timeout: int = 300,
) -> Optional[str]:
    """
    Run a review using a senior Ollama model when Claude is unavailable.
    Extracts [FILE: path] blocks from the response and writes them to disk.
    Returns a short summary string, or None on failure.
    """
    ctx = load_prompt_context()
    diff = get_git_diff(project_dir)
    failed = [s for s in completed_subtasks if s.status == "failed"]
    failed_str = "\n".join(f"- Subtask {s.id}: {s.description}" for s in failed) or "None"
    self_tasks_str = "\n".join(f"- {t}" for t in plan.self_tasks) or "None"

    prompt = textwrap.dedent(f"""
        You are a senior software engineer doing a corrective review.

        ## Original Task
        {task.description}

        ## Failed Subtasks (you must implement these)
        {failed_str}

        ## Tasks Reserved for You
        {self_tasks_str}

        ## Current Git Diff
        ```diff
        {diff if diff else "(no changes yet)"}
        ```

        ## Review Instructions
        {ctx["review_instructions"]}

        ## Output Format
        For every file you create or modify, output it as a fenced code block with a
        [FILE: path] marker as the first line inside the fence. Example:

        ```typescript
        [FILE: src/components/Foo.tsx]
        <full file content>
        ```

        After all file blocks, write a short summary of what you changed and why.
    """).strip()

    output = run_senior_model(prompt, model, timeout=agent_timeout)
    if not output:
        return None

    # Extract and apply any file blocks
    files = extract_files_from_agent_output(output, [])
    for rel_path, content in files.items():
        if "\n" in rel_path or len(rel_path) > 255:
            log(f"  ✗ Senior model returned invalid file path (skipped): {rel_path[:80]}...", YELLOW)
            continue
        full_path = project_dir / rel_path
        try:
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_text(content)
            log(f"  ✓ Senior model wrote {rel_path}", GREEN)
        except OSError as e:
            log(f"  ✗ Senior model could not write {rel_path}: {e}", YELLOW)

    # Return everything after the last code block as the summary, or a generic one
    summary = re.sub(r"```.*?```", "", output, flags=re.DOTALL).strip()
    return summary or "Senior model review complete."


def senior_commit(
    task: "TaskSource",
    plan: "Plan",
    review_summary: str,
    project_dir: Path,
    account: str,
    model: str,
    no_pr: bool,
    agent_timeout: int = 300,
) -> None:
    """
    Commit and push using direct git/gh commands, with commit message from senior model.
    Used when Claude is unavailable for the commit step.
    """
    # Generate commit message
    msg_prompt = textwrap.dedent(f"""
        Write a git commit message for the following change.
        Format: <type>: <short description>
        Types: feat, fix, refactor, test, docs, chore
        One line only. No explanation. No co-authored-by lines.

        Task: {task.description[:300]}
        Summary: {review_summary[:300]}
    """).strip()

    commit_msg = run_senior_model(msg_prompt, model, timeout=60)
    if not commit_msg or "\n" in commit_msg.strip():
        # Fallback: derive from task description
        first_line = task.description.splitlines()[0][:60]
        commit_msg = f"feat: {first_line}"
    commit_msg = commit_msg.strip().splitlines()[0]  # ensure single line

    # Stage, commit, push — pass account env so git credential helper uses the right account
    env = _build_env(account)
    subprocess.run(["git", "add", "-A"], cwd=project_dir, env=env, check=True)
    commit_result = subprocess.run(
        ["git", "commit", "-m", commit_msg],
        capture_output=True, text=True, cwd=project_dir, env=env,
    )
    if commit_result.returncode != 0:
        output = commit_result.stdout + commit_result.stderr
        if "nothing to commit" in output or "nothing added to commit" in output:
            log("  ⚠ Nothing to commit — no changes were made. Skipping push and PR creation.", YELLOW)
        else:
            log(f"  ✗ git commit failed: {output.strip()}", RED)
        return
    push_result = subprocess.run(
        ["git", "push", "-u", "origin", plan.branch_name],
        capture_output=True, text=True, cwd=project_dir, env=env,
    )
    if push_result.returncode != 0:
        log(f"  ✗ git push failed: {push_result.stderr.strip()}", RED)
        return
    log(f"  ✓ Committed and pushed: {commit_msg}", GREEN)

    if no_pr:
        return

    # Check if there are commits to PR before attempting
    diff_check = subprocess.run(
        ["git", "log", f"main..{plan.branch_name}", "--oneline"],
        capture_output=True, text=True, cwd=project_dir, env=env,
    )
    if not diff_check.stdout.strip():
        log("  ⚠ No commits between main and branch — skipping PR creation.", YELLOW)
        return

    # Create PR/MR
    platform = detect_platform(account)
    title = commit_msg
    body = review_summary[:1000]
    issue_ref = f"\n\nCloses #{task.github_issue_number}" if task.github_issue_number else ""

    if platform == "github":
        pr_result = subprocess.run(
            ["gh", "pr", "create",
             "--title", title,
             "--body", body + issue_ref,
             "--head", plan.branch_name,
             "--base", "main"],
            capture_output=True, text=True, cwd=project_dir, env=env,
        )
        if pr_result.returncode == 0:
            pr_url = pr_result.stdout.strip()
            log(f"  ✓ PR created: {pr_url}", GREEN)
        else:
            log(f"  ✗ gh pr create failed: {pr_result.stderr.strip()}", RED)
    elif platform == "gitlab":
        mr_result = subprocess.run(
            ["glab", "mr", "create",
             "--title", title,
             "--description", body + issue_ref,
             "--source-branch", plan.branch_name,
             "--target-branch", "main"],
            capture_output=True, text=True, cwd=project_dir, env=env,
        )
        if mr_result.returncode == 0:
            log(f"  ✓ MR created: {mr_result.stdout.strip()}", GREEN)
        else:
            log(f"  ✗ glab mr create failed: {mr_result.stderr.strip()}", RED)
    else:
        log("  ℹ Bitbucket PR creation not automated — open one manually in the web UI.", YELLOW)


def _fix_invalid_json_escapes(s: str) -> str:
    """Strip backslashes before characters that aren't valid JSON escape sequences."""
    valid = set('"\\/ bfnrtu')
    result = []
    i = 0
    while i < len(s):
        if s[i] == '\\' and i + 1 < len(s) and s[i + 1] not in valid:
            i += 1  # drop the backslash, keep the next char
        else:
            result.append(s[i])
            i += 1
    return ''.join(result)


def extract_json(text: str) -> Optional[dict | list]:
    """Extract the first JSON object or array from a Claude response."""
    if not isinstance(text, str):
        return None

    def try_parse(s: str) -> Optional[dict | list]:
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
        try:
            return json.loads(_fix_invalid_json_escapes(s))
        except json.JSONDecodeError:
            return None

    block_match = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.DOTALL)
    if block_match:
        result = try_parse(block_match.group(1))
        if result is not None:
            return result

    for match in re.finditer(r"(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\[[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\])", text, re.DOTALL):
        result = try_parse(match.group(1))
        if result is not None:
            return result

    return None

# ── Phase 1: Planning ────────────────────────────────────────────────

def build_planning_prompt(task: TaskSource, project_dir: Path, max_agents: int, wip_diff: str = "") -> str:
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

    wip_section = ""
    if wip_diff:
        wip_section = textwrap.dedent(f"""
        ## Work Already in Progress
        The following changes were already in the working tree before this run started.
        When planning subtasks, account for this existing work — do not redo it.
        ```diff
        {wip_diff}
        ```
        """).strip()

    return textwrap.dedent(f"""
        You are a senior software architect. Analyse the task below and produce a
        structured execution plan. You must respond with ONLY a JSON object — no
        prose before or after, no markdown outside the JSON block.

        ## Project Context (CLAUDE.md)
        {project_context}

        ## Project Files
        {file_tree}

        {wip_section}

        ## Task
        {task.description}

        ## Instructions
        Break the task into subtasks. Each subtask will be executed by a separate
        local LLM agent that can only read and write the files assigned to it.

        Rules:
        - No two subtasks may write to the same file. Partition carefully.
        - Assign complexity: "simple" (boilerplate, types, configs),
          "standard" (typical implementation), "complex" (extremely tricky cross-cutting logic only)
        - Use "complex" very sparingly — most tasks are "simple" or "standard".
          "complex" items go in self_tasks and are handled by the reviewer after agents finish.
        - The vast majority of subtasks should be "simple" or "standard", not "complex".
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

def build_agent_prompt(subtask: Subtask, project_dir: Path, task_description: str, wip_diff: str = "") -> str:
    context_blocks = []
    for rel_path in subtask.files_to_read:
        full_path = project_dir / rel_path
        if full_path.is_file():
            content = full_path.read_text()[:4000]
            context_blocks.append(f"### {rel_path}\n```\n{content}\n```")
        elif full_path.is_dir():
            context_blocks.append(f"### {rel_path}\n(this is a directory, not a file)")
        else:
            context_blocks.append(f"### {rel_path}\n(file does not exist yet — you may need to create it)")

    context_str = "\n\n".join(context_blocks) if context_blocks else "(no context files)"
    files_to_create = "\n".join(f"  - {f}" for f in subtask.files_to_write)

    claude_md = project_dir / "CLAUDE.md"
    project_standards = claude_md.read_text()[:3000] if claude_md.exists() else "(No project standards found)"

    wip_section = ""
    if wip_diff:
        wip_section = textwrap.dedent(f"""
        ## Work Already in Progress
        These changes existed in the working tree before this run. Build on them — do not
        undo or duplicate this work. Your output must be compatible with these changes.
        ```diff
        {wip_diff[:4000]}
        ```
        """).strip()

    return textwrap.dedent(f"""
        You are an expert software developer. Complete the subtask below precisely.
        Your code will be reviewed by a senior engineer. Write it as if it is going
        straight to production — no cleanup pass is expected.

        ## Project Standards
        {project_standards}

        ## Overall Task Context
        {task_description}

        ## Your Specific Subtask
        {subtask.description}

        ## Files You Must Produce
        {files_to_create}

        ## Existing Code Context
        {context_str}

        {wip_section}

        ## Code Quality Requirements
        You MUST meet all of these — code that fails any of them will be rejected:

        {load_prompt_context()["agent_quality_requirements"]}

        ## Output Rules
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
    Extract files from agent output, trying multiple marker formats in order.
    """
    files: dict[str, str] = {}

    # Strategy 1: [FILE: path] as first line inside the fence (canonical format)
    #   ```ts
    #   [FILE: src/foo.ts]
    #   <content>
    #   ```
    for m in re.finditer(r"```(?:\w+)?\n\[FILE:\s*([^\n]+?)\]\n(.*?)```", output, re.DOTALL):
        files[m.group(1).strip()] = m.group(2).strip()
    if files:
        return files

    # Strategy 2: [FILE: path] on a line *before* the opening fence
    #   [FILE: src/foo.ts]
    #   ```ts
    #   <content>
    #   ```
    for m in re.finditer(r"\[FILE:\s*([^\n]+?)\]\s*\n```(?:\w+)?\n(.*?)```", output, re.DOTALL):
        files[m.group(1).strip()] = m.group(2).strip()
    if files:
        return files

    # Strategy 3: comment-style marker as first line inside fence
    #   ```ts
    #   // [FILE: src/foo.ts]   or   # [FILE: src/foo.ts]
    #   <content>
    #   ```
    for m in re.finditer(r"```(?:\w+)?\n(?://|#)\s*\[FILE:\s*([^\n]+?)\]\n(.*?)```", output, re.DOTALL):
        files[m.group(1).strip()] = m.group(2).strip()
    if files:
        return files

    # Strategy 4: first line of a code block matches an expected filename or its basename
    blocks = list(re.finditer(r"```(?:\w+)?\n(.*?)```", output, re.DOTALL))
    for m in blocks:
        lines = m.group(1).splitlines()
        if not lines:
            continue
        first_line = lines[0].strip()
        for exp_path in expected_files:
            if exp_path in first_line or Path(exp_path).name in first_line:
                files[exp_path] = "\n".join(lines[1:]).strip()
                break
    if files:
        return files

    # Strategy 5: exactly one expected file and one code block — unambiguous match
    if len(expected_files) == 1 and len(blocks) == 1:
        content = blocks[0].group(1).strip()
        if content:
            files[expected_files[0]] = content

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
    agent_timeout: int = AGENT_TIMEOUT,
    wip_diff: str = "",
) -> Subtask:
    for attempt in range(MAX_RETRIES + 1):
        if attempt > 0:
            log(f"  ↺ Retrying subtask {subtask.id} (attempt {attempt + 1})...", YELLOW)
            subtask.retries += 1

        prompt = build_agent_prompt(subtask, project_dir, task_description, wip_diff=wip_diff)
        if attempt > 0:
            example_path = subtask.files_to_write[0] if subtask.files_to_write else "src/example.ts"
            files_list = "\n".join(f"  - {f}" for f in subtask.files_to_write)
            prompt += textwrap.dedent(f"""

                ## RETRY — Output Format Error

                Your previous response was rejected because it did not contain the required
                [FILE: path] markers. This is the ONLY accepted format:

                ```typescript
                [FILE: {example_path}]
                <full file content here>
                ```

                Files you MUST produce (one code block each):
                {files_list}

                Rules:
                - The [FILE: path] line must be the FIRST line inside the code fence.
                - Output ONLY code blocks. No prose, no explanation.
                - Do not skip any file.
            """).rstrip()

        log(f"  → Agent {subtask.id}: {subtask.description[:60]}...", BLUE)
        subtask.status = "running"

        try:
            # Use stream=True so the connection stays alive token-by-token,
            # avoiding disconnects on long responses from large models.
            chunks: list[str] = []
            async with client.stream(
                "POST",
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": model, "prompt": prompt, "stream": True},
                timeout=agent_timeout,
            ) as response:
                response.raise_for_status()
                async for raw_line in response.aiter_lines():
                    if not raw_line:
                        continue
                    try:
                        data = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    chunks.append(data.get("response", ""))
                    if data.get("done"):
                        break
            subtask.output = "".join(chunks)
        except httpx.TimeoutException:
            log(f"  ✗ Agent {subtask.id} timed out after {agent_timeout}s", RED)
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
                if "\n" in rel_path or len(rel_path) > 255:
                    log(f"  ✗ Agent {subtask.id} returned invalid path (skipped): {rel_path[:80]}...", YELLOW)
                    continue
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
    agent_timeout: int = AGENT_TIMEOUT,
    wip_diff: str = "",
) -> list[Subtask]:
    agent_subtasks = [s for s in plan.subtasks if s.complexity != "complex"]
    log(f"Running {len(agent_subtasks)} agent(s) (max parallel: {max_agents}, timeout: {agent_timeout}s)...", BOLD)

    semaphore = asyncio.Semaphore(max_agents)

    async def bounded_agent(subtask: Subtask, client: httpx.AsyncClient) -> Subtask:
        async with semaphore:
            return await run_agent(subtask, project_dir, task.description, model, client, agent_timeout, wip_diff=wip_diff)

    http_timeout = httpx.Timeout(connect=15.0, read=agent_timeout, write=30.0, pool=5.0)
    async with httpx.AsyncClient(timeout=http_timeout) as client:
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


def count_diff_lines(project_dir: Path, from_ref: Optional[str] = None) -> tuple[int, int]:
    """
    Return (added, deleted) line counts for changes since from_ref.
    If from_ref is None, counts uncommitted changes against HEAD.
    """
    if from_ref:
        cmd = ["git", "diff", "--numstat", f"{from_ref}..HEAD"]
    else:
        cmd = ["git", "diff", "--numstat", "HEAD"]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=project_dir)
    added = deleted = 0
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            try:
                added += int(parts[0])
                deleted += int(parts[1])
            except ValueError:
                pass  # binary files show '-' — skip
    return added, deleted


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
        You are a senior engineer doing a minimal corrective review of an AI-assisted
        implementation. Your role is to fix real problems only — not to rewrite working code.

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
        {load_prompt_context()["review_instructions"]}
    """).strip()


def build_commit_prompt(
    task: TaskSource,
    plan: Plan,
    review_summary: str,
    project_dir: Path,
    account: str = "personal",
) -> str:
    issue_str = ""
    if task.github_issue_number:
        issue_str = f"\nCloses #{task.github_issue_number}"

    platform = detect_platform(account)
    if platform == "gitlab":
        pr_instruction = (
            f"4. Create a merge request using `glab mr create "
            f"--source-branch {plan.branch_name} --target-branch main` with:\n"
            "           - A descriptive title\n"
            "           - A description listing what was implemented and how"
        )
    elif platform == "bitbucket":
        pr_instruction = (
            "4. Push the branch (PR creation on Bitbucket must be done manually in the web UI)."
        )
    else:  # github
        pr_instruction = (
            f"4. Create a PR using `gh pr create --base main --head {plan.branch_name}` with:\n"
            "           - A descriptive title\n"
            "           - A body listing what was implemented and how"
        )

    return textwrap.dedent(f"""
        The implementation is complete and reviewed. Now commit and ship.

        ## Task
        {task.description}

        ## Branch
        {plan.branch_name}

        ## Review Summary
        {review_summary}

        ## Instructions
        1. Stage all changes: `git add -A`
        2. Check whether anything was staged: `git diff --cached --stat`
           - If the output is empty (nothing staged), stop immediately. Do NOT commit,
             push, or create a PR — there is nothing to ship.
        3. Commit with a clear, descriptive message summarising what changed.
           Format: `<type>: <short description>`
           Types: feat, fix, refactor, test, docs, chore
        4. Push the branch: `git push -u origin {plan.branch_name}`
        {pr_instruction}{issue_str}

        ## Important
        - Do NOT include any co-authored-by, generated-by, or AI attribution in the
          commit message or PR/MR description. Write everything as a normal human commit.

        Do all of this now.
    """).strip()

# ── Git helpers ──────────────────────────────────────────────────────

def get_wip_diff(project_dir: Path) -> str:
    """
    Check for uncommitted changes.
    - If the repo is in a broken state (merge conflict, rebase), exits immediately.
    - If there are modified/added/deleted files, logs a notice and returns their diff
      so agents can build on the existing work rather than ignore it.
    - Untracked files (??) are ignored.
    - Returns an empty string if the working tree is clean.

    Note: git checkout -b carries uncommitted changes to the new branch automatically,
    so no stashing is needed — we just capture the diff for prompt context.
    """
    git_dir = project_dir / ".git"
    if isinstance(git_dir, Path):
        if (git_dir / "MERGE_HEAD").exists():
            log("ERROR: Repo is in a merge conflict state. Resolve it before running.", RED)
            sys.exit(1)
        if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
            log("ERROR: Repo is in a rebase state. Finish or abort it before running.", RED)
            sys.exit(1)

    result = subprocess.run(
        ["git", "status", "--porcelain"],
        capture_output=True, text=True, cwd=project_dir
    )
    dirty = [l for l in result.stdout.splitlines() if not l.startswith("??")]
    if not dirty:
        return ""

    log(f"  ⚠ Working tree has {len(dirty)} uncommitted file(s) — carrying into branch:", YELLOW)
    for line in dirty[:10]:
        log(f"    {line}", YELLOW)
    log("  → Agents will be given this diff as context so they build on existing work.", YELLOW)

    diff_result = subprocess.run(
        ["git", "diff", "HEAD"],
        capture_output=True, text=True, cwd=project_dir
    )
    return diff_result.stdout[:6000]


def git_create_branch(branch_name: str, project_dir: Path) -> Optional[str]:
    """Create (or uniquify) a branch and return the actual branch name used, or None on failure."""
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
        return None
    log(f"  ✓ Created branch: {branch_name}", GREEN)
    return branch_name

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
    parser.add_argument("--agents",        type=int, default=2,   help="Max parallel Ollama agents (default: 2)")
    parser.add_argument("--agent-timeout", type=int, default=AGENT_TIMEOUT, help=f"Seconds to wait per agent (default: {AGENT_TIMEOUT})")
    parser.add_argument("--model",         default="deepseek-coder:6.7b", help="Ollama model name")
    parser.add_argument("--senior-model",  default="", help="Ollama model to use as fallback if Claude is unavailable")
    parser.add_argument("--no-claude",   action="store_true", help="Skip Claude entirely; use --senior-model for planning, review, and commit")
    parser.add_argument("--account",     default="personal",
                        help="Account name — must match a ~/.claude-<name> credential directory (default: personal)")
    parser.add_argument("--dry-run",     action="store_true", help="Plan only — don't run agents or commit")
    parser.add_argument("--no-pr",       action="store_true", help="Commit but skip PR creation")
    parser.set_defaults(**load_run_config())
    args = parser.parse_args()
    save_run_config(args)

    if args.no_claude and not args.senior_model:
        log("ERROR: --no-claude requires --senior-model to be set.", RED)
        log("  Example: --senior-model qwen3-coder:30b", YELLOW)
        sys.exit(1)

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
    if args.source == "github" or args.source.startswith("github:"):
        specific_number = None
        if args.source.startswith("github:"):
            try:
                specific_number = int(args.source[len("github:"):])
            except ValueError:
                log(f"ERROR: Invalid issue number in source: {args.source}", RED)
                sys.exit(1)
        task = resolve_github_task(project_dir, args.account, repo=args.repo, issue_number=specific_number)
    else:
        task = resolve_task_source(args.source, project_dir)
        # Route plan modes
        if task.kind == "github-plan":
            create_github_issues_from_prompt(task.description, project_dir, args.account)
            return
        elif task.kind == "tasks-plan":
            create_tasks_md_from_prompt(task.description, project_dir, args.account)
            return
        elif task.kind == "both-plan":
            create_both_from_prompt(task.description, project_dir, args.account)
            return
    log(f"Task: {task.description[:200]}{'...' if len(task.description) > 200 else ''}", BOLD)

    # ── Step 2: Plan ─────────────────────────────────────────────────
    log_phase("STEP 2 / 5 — Planning (Claude)")

    # Capture any uncommitted changes now — they'll carry to the new branch automatically
    # and are injected into planning + agent prompts so agents build on them.
    wip_diff = get_wip_diff(project_dir)

    planning_prompt = build_planning_prompt(task, project_dir, args.agents, wip_diff=wip_diff)

    if args.no_claude:
        log("  Local-only mode — using senior model for planning...", YELLOW)
        plan_output = run_senior_model(planning_prompt, args.senior_model, timeout=args.agent_timeout)
    else:
        plan_output = run_claude(planning_prompt, project_dir, args.account, label="Claude Planner")
        if not plan_output and args.senior_model:
            log(f"  Claude unavailable — falling back to senior model for planning...", YELLOW)
            plan_output = run_senior_model(planning_prompt, args.senior_model, timeout=args.agent_timeout)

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
        if not plan_output:
            log("ERROR: Claude Re-Planner failed (no output). Check authentication and try again.", RED)
            sys.exit(1)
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

    # ── Step 3: Create branch ────────────────────────────────────────
    log_phase("STEP 3 / 5 — Creating Branch")
    # Always branch from an up-to-date main
    git_env = _build_env(args.account)
    checkout_result = subprocess.run(
        ["git", "checkout", "main"], capture_output=True, text=True, cwd=project_dir, env=git_env
    )
    if checkout_result.returncode != 0:
        log(f"  ✗ Could not checkout main: {checkout_result.stderr.strip()}", RED)
        sys.exit(1)
    pull_result = subprocess.run(
        ["git", "pull"], capture_output=True, text=True, cwd=project_dir, env=git_env
    )
    if pull_result.returncode != 0:
        log(f"  ✗ git pull failed: {pull_result.stderr.strip()}", RED)
        sys.exit(1)
    log(f"  ✓ Checked out and pulled main", GREEN)
    base_sha_result = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=project_dir
    )
    base_sha = base_sha_result.stdout.strip() if base_sha_result.returncode == 0 else None
    actual_branch = git_create_branch(plan.branch_name, project_dir)
    if actual_branch is None:
        sys.exit(1)
    plan.branch_name = actual_branch  # keep in sync if a timestamp suffix was added

    # ── Step 4: Run agents ───────────────────────────────────────────
    log_phase("STEP 4 / 5 — Running Local LLM Agents")
    completed_subtasks = asyncio.run(
        run_all_agents(plan, project_dir, task, args.model, args.agents, args.agent_timeout, wip_diff=wip_diff)
    )

    done_count   = sum(1 for s in completed_subtasks if s.status == "done")
    failed_count = sum(1 for s in completed_subtasks if s.status == "failed")
    log(f"\nAgent results: {done_count} succeeded, {failed_count} failed")
    if not completed_subtasks:
        log("  ⚠ No agent subtasks were scheduled (planner put everything in self_tasks).", YELLOW)
    agent_added, agent_deleted = count_diff_lines(project_dir)

    # ── Step 5: Claude review, self-tasks, commit, PR ────────────────
    reviewer_label = "Claude Code"  # updated below if senior model was used
    senior_model_short = args.senior_model.split(":")[0] if args.senior_model else "senior"

    log_phase("STEP 5 / 5 — Review, Self-Tasks & Commit")

    review_prompt = build_review_prompt(task, plan, completed_subtasks, project_dir)

    if args.no_claude:
        log("  Local-only mode — using senior model for review...", YELLOW)
        review_summary = senior_review(
            task, plan, completed_subtasks, project_dir,
            args.senior_model, args.agent_timeout
        )
        reviewer_label = senior_model_short
    else:
        review_summary = run_claude(review_prompt, project_dir, args.account,
                                    timeout=CLAUDE_TIMEOUT, label="Claude Reviewer")
        if review_summary is None and args.senior_model:
            log(f"\n  Claude unavailable — falling back to senior model for review...", YELLOW)
            review_summary = senior_review(
                task, plan, completed_subtasks, project_dir,
                args.senior_model, args.agent_timeout
            )
            reviewer_label = f"Claude→{senior_model_short}"

    if review_summary is None:
        log("\nERROR: Reviewer failed — aborting commit and PR.", RED)
        log("Fix any issues and re-run, or increase CLAUDE_TIMEOUT.", YELLOW)
        sys.exit(1)

    platform = detect_platform(args.account)
    if args.no_claude:
        log("  Local-only mode — using senior model for commit...", YELLOW)
        senior_commit(task, plan, review_summary, project_dir, args.account,
                      args.senior_model, no_pr=args.no_pr, agent_timeout=args.agent_timeout)
    elif not args.no_pr:
        commit_prompt = build_commit_prompt(task, plan, review_summary, project_dir, args.account)
        commit_ok = run_claude(commit_prompt, project_dir, args.account,
                               timeout=CLAUDE_TIMEOUT, label="Claude Committer")
        if commit_ok is None and args.senior_model:
            log(f"\n  Claude unavailable — falling back to senior model for commit...", YELLOW)
            senior_commit(task, plan, review_summary, project_dir, args.account,
                          args.senior_model, no_pr=False, agent_timeout=args.agent_timeout)
            reviewer_label = f"Claude→{senior_model_short}"
    else:
        commit_prompt = build_commit_prompt(task, plan, review_summary, project_dir, args.account)
        commit_prompt += "\n\nNOTE: Skip PR/MR creation. Just commit and push the branch."
        commit_ok = run_claude(commit_prompt, project_dir, args.account,
                               timeout=CLAUDE_TIMEOUT, label="Claude Committer")
        if commit_ok is None and args.senior_model:
            log(f"\n  Claude unavailable — falling back to senior model for commit...", YELLOW)
            senior_commit(task, plan, review_summary, project_dir, args.account,
                          args.senior_model, no_pr=True, agent_timeout=args.agent_timeout)
            reviewer_label = f"Claude→{senior_model_short}"

    # ── Line count breakdown ──────────────────────────────────────────
    if base_sha:
        total_added, total_deleted = count_diff_lines(project_dir, from_ref=base_sha)
    else:
        total_added, total_deleted = agent_added, agent_deleted
    reviewer_added   = max(0, total_added   - agent_added)
    reviewer_deleted = max(0, total_deleted - agent_deleted)

    log(f"\n{'─'*48}", BOLD)
    log(f"  {'':20s} {'Added':>8}  {'Deleted':>8}  {'Total':>8}")
    log(f"  {'Local LLM agents':20s} {agent_added:>8}  {agent_deleted:>8}  {agent_added + agent_deleted:>8}")
    log(f"  {reviewer_label:20s} {reviewer_added:>8}  {reviewer_deleted:>8}  {reviewer_added + reviewer_deleted:>8}")
    log(f"  {'─'*44}")
    log(f"  {'TOTAL':20s} {total_added:>8}  {total_deleted:>8}  {total_added + total_deleted:>8}")
    log(f"{'─'*48}", BOLD)

    # ── Close issue ───────────────────────────────────────────────────
    if task.github_issue_number:
        log(f"\nClosing issue #{task.github_issue_number}...", BLUE)
        _close_issue(args.account, project_dir, task.github_issue_number, plan.branch_name)
        log(f"  ✓ Issue #{task.github_issue_number} closed", GREEN)

    # ── Done ─────────────────────────────────────────────────────────
    elapsed = time.time() - start_time
    log(f"\n✓ Orchestration complete in {elapsed:.0f}s")
    if task.github_issue_url:
        log(f"  Issue: {task.github_issue_url}", BLUE)
    log(f"  Branch: {plan.branch_name}", BLUE)
    pr_label = "MR" if platform == "gitlab" else "PR"
    log(f"\nReview the {pr_label} when ready.\n", BOLD)


if __name__ == "__main__":
    main()