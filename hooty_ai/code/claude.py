"""Running Claude Code non-interactively (the planner, reviewer, and committer)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import paths
from .console import BLUE, GREEN, RED, YELLOW, fail, log

CLAUDE_TIMEOUT = 600  # seconds
# These must match the installed Claude Code CLI (`claude --help`).
CLAUDE_FLAGS = ["--dangerously-skip-permissions", "--print"]
CLAUDE_PROMPT_FLAG = "-p"


def run_claude(
    prompt: str,
    project_dir: Path,
    account: str,
    timeout: int = CLAUDE_TIMEOUT,
    label: str = "Claude",
) -> str | None:
    """Run Claude Code in the project with the account's login. Returns its output or None."""
    log(f"  → Calling {label}...", BLUE)
    try:
        result = subprocess.run(
            [paths.command("claude"), *CLAUDE_FLAGS, CLAUDE_PROMPT_FLAG, prompt],
            capture_output=True,
            text=True,
            cwd=project_dir,
            timeout=timeout,
            env=paths.build_env(account),
        )
    except subprocess.TimeoutExpired:
        log(f"  ✗ {label} timed out after {timeout}s", RED)
        return None
    except FileNotFoundError as e:
        raise fail(
            "`claude` CLI not found. Is Claude Code installed?",
            "Install: npm install -g @anthropic-ai/claude-code",
            "Verify:  claude --help",
        ) from e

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
