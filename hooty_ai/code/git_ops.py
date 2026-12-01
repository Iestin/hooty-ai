"""Git commands the pipeline runs in the project folder."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from .console import GREEN, RED, YELLOW, fail, log


def git(project_dir: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=project_dir, env=env)


def head_sha(project_dir: Path) -> str | None:
    result = git(project_dir, "rev-parse", "HEAD")
    return result.stdout.strip() if result.returncode == 0 else None


def file_tree(project_dir: Path, limit: int = 3000, max_depth: int = 3) -> str:
    """Files up to three levels deep (without .git), for the planning prompt."""
    files = []
    for root, dirs, names in os.walk(project_dir):
        depth = len(Path(root).relative_to(project_dir).parts)
        # Prune instead of filtering afterwards, so big folders like node_modules aren't walked.
        dirs[:] = [] if depth + 1 >= max_depth else sorted(d for d in dirs if d != ".git")
        files += [f"./{Path(root, name).relative_to(project_dir)}" for name in sorted(names)]
    return "\n".join(files)[:limit]


def diff(project_dir: Path, limit: int = 8000) -> str:
    """Uncommitted changes (against HEAD when there is one)."""
    args = ["diff", "HEAD"] if head_sha(project_dir) else ["diff"]
    return git(project_dir, *args).stdout[:limit]


def count_diff_lines(project_dir: Path, from_ref: str | None = None) -> tuple[int, int]:
    """(added, deleted) lines since from_ref, or uncommitted changes when it's None."""
    args = ["diff", "--numstat", f"{from_ref}..HEAD" if from_ref else "HEAD"]
    added = deleted = 0
    for line in git(project_dir, *args).stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            added += int(parts[0])  # binary files show "-" and are skipped
            deleted += int(parts[1])
    return added, deleted


def wip_diff(project_dir: Path) -> str:
    """The diff of uncommitted changes to tracked files, so agents build on them.

    Stops the run if the repo is mid-merge or mid-rebase. `git checkout -b` carries these
    changes to the new branch, so nothing needs stashing.
    """
    git_dir = project_dir / ".git"
    if (git_dir / "MERGE_HEAD").exists():
        raise fail("Repo is in a merge conflict state. Resolve it before running.")
    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
        raise fail("Repo is in a rebase state. Finish or abort it before running.")

    status = git(project_dir, "status", "--porcelain").stdout.splitlines()
    dirty = [line for line in status if not line.startswith("??")]
    if not dirty:
        return ""
    log(f"  ⚠ Working tree has {len(dirty)} uncommitted file(s) — carrying into branch:", YELLOW)
    for line in dirty[:10]:
        log(f"    {line}", YELLOW)
    log("  → Agents will be given this diff as context so they build on existing work.", YELLOW)
    return git(project_dir, "diff", "HEAD").stdout[:6000]


def update_main(project_dir: Path, env: dict) -> None:
    """Check out main and pull, so new branches start from the latest main."""
    checkout = git(project_dir, "checkout", "main", env=env)
    if checkout.returncode != 0:
        raise fail(f"Could not checkout main: {checkout.stderr.strip()}")
    pull = git(project_dir, "pull", env=env)
    if pull.returncode != 0:
        raise fail(f"git pull failed: {pull.stderr.strip()}")
    log("  ✓ Checked out and pulled main", GREEN)


def create_branch(branch_name: str, project_dir: Path) -> str:
    """Create and switch to a branch (timestamped if the name is taken). Returns its name."""
    if branch_name.startswith("-"):  # would be read as an option
        raise fail(f"Invalid branch name from the plan: {branch_name!r}")
    if git(project_dir, "rev-parse", "--verify", branch_name).returncode == 0:
        branch_name = f"{branch_name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        log(f"  Branch already exists, using: {branch_name}", YELLOW)
    result = git(project_dir, "checkout", "-b", branch_name)
    if result.returncode != 0:
        log(f"  ✗ Could not create branch '{branch_name}': {result.stderr.strip()}", RED)
        raise fail(f"Could not create branch '{branch_name}'")
    log(f"  ✓ Created branch: {branch_name}", GREEN)
    return branch_name


def commit_and_push(project_dir: Path, message: str, branch: str, env: dict) -> bool:
    """Stage everything, commit, and push. False if there was nothing to commit or it failed."""
    git(project_dir, "add", "-A", env=env)
    commit = git(project_dir, "commit", "-m", message, env=env)
    if commit.returncode != 0:
        output = commit.stdout + commit.stderr
        if "nothing to commit" in output or "nothing added to commit" in output:
            log(
                "  ⚠ Nothing to commit — no changes were made. Skipping push and PR creation.",
                YELLOW,
            )
        else:
            log(f"  ✗ git commit failed: {output.strip()}", RED)
        return False
    push = git(project_dir, "push", "-u", "origin", branch, env=env)
    if push.returncode != 0:
        log(f"  ✗ git push failed: {push.stderr.strip()}", RED)
        return False
    log(f"  ✓ Committed and pushed: {message}", GREEN)
    return True


def has_commits_ahead_of_main(project_dir: Path, branch: str, env: dict) -> bool:
    return bool(git(project_dir, "log", f"main..{branch}", "--oneline", env=env).stdout.strip())
