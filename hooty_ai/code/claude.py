"""Running Claude Code non-interactively (the planner, reviewer, and committer)."""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from collections.abc import Iterator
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


HEARTBEAT_SECONDS = 15  # how long a stream may be silent before it sends a keep-alive
_END = object()


def stream_claude(
    prompt: str,
    project_dir: Path,
    account: str,
    timeout: int = CLAUDE_TIMEOUT,
    heartbeat: float = HEARTBEAT_SECONDS,
) -> Iterator[str | int | None]:
    """Run Claude Code and yield its output as it comes.

    Yields text lines, None after `heartbeat` seconds of silence (so a page can send a
    keep-alive), and finally the exit code (an int; 124 on timeout, 127 if not found).
    If the consumer stops early (e.g. the browser disconnects), Claude is stopped too.
    """
    cmd = [paths.command("claude"), *CLAUDE_FLAGS, CLAUDE_PROMPT_FLAG, prompt]
    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            cwd=project_dir,
            env=paths.build_env(account),
        )
    except OSError as e:
        yield f"Could not run Claude Code: {e}"
        yield 127
        return

    lines: queue.Queue = queue.Queue()

    def read() -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                lines.put(line)
        finally:
            lines.put(_END)

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                yield f"\n[Claude timed out after {timeout}s]\n"
                yield 124
                return
            try:
                line = lines.get(timeout=min(heartbeat, remaining))
            except queue.Empty:
                yield None
                continue
            if line is _END:
                break
            yield line
        yield process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
