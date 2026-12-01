"""Pull request reviews: Claude's review prompt, fixing feedback on the PR branch, saved drafts.

Platform calls (list, view, submit, merge, checkout) live in platforms.py.
"""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from . import paths, platforms
from .claude import stream_claude

MAX_PROMPT_DIFF = 100_000  # characters of diff Claude sees
MAX_CONTEXT = 3_000  # characters of the project's CLAUDE.md
MAX_REVIEW_TEXT = 200_000
MAX_INSTRUCTIONS = 4_000
MAX_COMMENTS = 500
MAX_COMMENT = 20_000
MAX_FILE_NAME = 1_000


class ReviewRequestError(ValueError):
    """A review request with missing or invalid fields."""


# ── Prompts ──────────────────────────────────────────────────────────

_REVIEW_RULES = """\
You are a senior software engineer providing a second-layer review of a pull request.
The code has already been written and reviewed once. Your job is to catch real problems
that could break the application, compromise security, or cause data loss.

Focus ONLY on:
- Bugs, logic errors, and incorrect behavior
- Security vulnerabilities (injection, auth issues, exposed secrets)
- Data integrity problems (missing constraints, race conditions)
- Runtime errors (missing imports, wrong types, null references)
- Deployment blockers (misconfiguration, missing migrations)

Do NOT comment on:
- Code style, naming, or formatting preferences
- Missing features or nice-to-haves that aren't in the PR's scope
- Unused imports, missing trailing newlines, or other lint-level issues
- How you would have written it differently
- Test coverage unless there is a specific untested bug

Be concise. Reference file names and line numbers from the diff.
If the code has no real problems, say so briefly — don't invent issues."""


def project_context(project_dir: Path) -> str:
    """The start of the project's CLAUDE.md, if it has one inside the project."""
    try:
        path = paths.resolve_inside(project_dir, "CLAUDE.md")
        return path.read_text(errors="replace")[:MAX_CONTEXT] if path.is_file() else ""
    except (paths.UnsafePathError, OSError):
        return ""


def review_prompt(pr: dict, instructions: str, context: str) -> str:
    parts = [_REVIEW_RULES]
    if context:
        parts += ["", "## Project Context (CLAUDE.md)", context]
    if instructions:
        parts += ["", "## Additional Review Instructions", instructions]
    parts += ["", f"## PR #{pr['number']}: {pr.get('title', '')}"]
    if pr.get("body"):
        parts += ["", "### Description", pr["body"]]
    parts += ["", "### Diff", (pr.get("diff") or "")[:MAX_PROMPT_DIFF]]
    return "\n".join(parts)


def fix_prompt(pr: dict, review_text: str, comments: list[dict], context: str) -> str:
    parts = [
        "You are a senior software engineer. A reviewer has left feedback on a pull request.",
        "Your job is to address ALL feedback by making the necessary code changes.",
        "",
        f"## PR #{pr['number']}: {pr.get('title', '')}",
    ]
    if review_text:
        parts += ["", "## Review Feedback", review_text]
    if comments:
        parts += ["", "## File-specific Comments"]
        parts += [f"**{c['file'] or 'general'}**: {c['comment']}" for c in comments]
    if context:
        parts += ["", "## Project Context (CLAUDE.md)", context]
    parts += [
        "",
        "Address each piece of feedback by editing the relevant files, then commit your",
        'changes with a message starting with "fix: address review comments".',
        "Do not push and do not switch branches: Hooty pushes the branch when you finish.",
    ]
    return "\n".join(parts)


# ── Request checks ───────────────────────────────────────────────────


def clean_text(value, limit: int, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ReviewRequestError(f"{field} must be text")
    value = value.strip()
    if len(value) > limit:
        raise ReviewRequestError(f"{field} is too long (max {limit} characters)")
    return value


def clean_comments(value) -> list[dict]:
    """[{file, comment}] from a request, or {file: comment} as saved by the page."""
    if value is None:
        return []
    if isinstance(value, dict):
        value = [{"file": k, "comment": v} for k, v in value.items()]
    if not isinstance(value, list) or len(value) > MAX_COMMENTS:
        raise ReviewRequestError(f"comments must be a list of at most {MAX_COMMENTS}")
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise ReviewRequestError("Each comment must be an object")
        file = clean_text(item.get("file"), MAX_FILE_NAME, "file")
        comment = clean_text(item.get("comment"), MAX_COMMENT, "comment")
        if comment:
            cleaned.append({"file": file, "comment": comment})
    return cleaned


# ── Saved review drafts ──────────────────────────────────────────────


class ReviewStore:
    """Review text and file comments per PR: <root>/<account>/<project>/<number>.json."""

    def __init__(self, root: Path):
        self.root = root

    def _path(self, account: str, project: str, number: int) -> Path:
        if not (paths.is_valid_name(account) and paths.is_valid_name(project)):
            raise ReviewRequestError("Invalid account or project")
        return self.root / account / project / f"{int(number)}.json"

    def load(self, account: str, project: str, number: int) -> dict | None:
        path = self._path(account, project, number)
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def save(self, account: str, project: str, number: int, body: dict) -> dict:
        comments = clean_comments(body.get("file_comments"))
        data = {
            "review_text": clean_text(body.get("review_text"), MAX_REVIEW_TEXT, "review_text"),
            "instructions": clean_text(body.get("instructions"), MAX_INSTRUCTIONS, "instructions"),
            "file_comments": {c["file"]: c["comment"] for c in comments},
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = self._path(account, project, number)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2))
        temp.replace(path)
        return data


# ── Streams (Server-Sent Events payloads) ────────────────────────────
# Each stream yields dicts ({"token": text} or {"done": True, "ok": bool}) and None as a
# heartbeat, which the route turns into an SSE keep-alive comment.


def stream_review(prompt: str, project_dir: Path, account: str) -> Iterator[dict | None]:
    ok = True
    for item in stream_claude(prompt, project_dir, account):
        if isinstance(item, int):
            ok = item == 0
            if not ok:
                yield {"token": f"\n[Claude exited with code {item}]"}
        elif item is None:
            yield None
        else:
            yield {"token": item}
    yield {"done": True, "ok": ok}


_busy_projects: set[Path] = set()
_busy_lock = threading.Lock()


def _git(project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=project_dir, timeout=60
    )


def stream_fix(account: str, project_dir: Path, pr: dict, prompt: str) -> Iterator[dict | None]:
    """Check out the PR branch, let Claude fix and commit, push, then go back.

    Refuses to start if the project has uncommitted changes (checking out would lose or
    mix them) or another fix is already running in the same project.
    """
    key = project_dir.resolve()
    with _busy_lock:
        if key in _busy_projects:
            yield {"token": "[Another fix is already running in this project]"}
            yield {"done": True, "ok": False}
            return
        _busy_projects.add(key)
    try:
        yield from _fix_steps(account, project_dir, pr, prompt)
    finally:
        with _busy_lock:
            _busy_projects.discard(key)


def _fix_steps(account: str, project_dir: Path, pr: dict, prompt: str) -> Iterator[dict | None]:
    def fail(message: str) -> Iterator[dict]:
        yield {"token": f"[{message}]\n"}
        yield {"done": True, "ok": False}

    try:
        status = _git(project_dir, "status", "--porcelain")
        start = _git(project_dir, "rev-parse", "--abbrev-ref", "HEAD")
    except (OSError, subprocess.TimeoutExpired) as e:
        yield from fail(f"git failed: {e}")
        return
    if status.returncode != 0 or start.returncode != 0:
        yield from fail("The project folder isn't a git repo")
        return
    if status.stdout.strip():
        yield from fail("The project has uncommitted changes. Commit or stash them first")
        return
    start_branch = start.stdout.strip()

    try:
        platforms.checkout_pull_request(account, project_dir, pr)
    except platforms.PullRequestError as e:
        yield from fail(f"Could not check out the PR branch: {e.message}")
        return
    yield {"token": "Checked out the PR branch. Running Claude...\n\n"}

    ok = True
    try:
        for item in stream_claude(prompt, project_dir, account):
            if isinstance(item, int):
                ok = item == 0
                if not ok:
                    yield {"token": f"\n[Claude exited with code {item}]\n"}
            elif item is None:
                yield None
            else:
                yield {"token": item}

        if ok:
            yield {"token": "\nPushing the branch...\n"}
            try:
                pushed = platforms.run_cli(account, project_dir, ["git", "push"], 120)
            except platforms.PullRequestError as e:
                pushed = None
                yield {"token": f"[Push failed: {e.message}]\n"}
            if pushed is not None:
                output = (pushed.stdout + pushed.stderr).strip()
                if output:
                    yield {"token": output + "\n"}
                ok = pushed.returncode == 0
                if not ok:
                    yield {"token": "[Push failed]\n"}
    finally:
        restored = _restore_branch(project_dir, start_branch)
    if not restored:
        yield {
            "token": f"[Could not switch back to {start_branch}: the project is still on "
            "the PR branch]\n"
        }
    yield {"done": True, "ok": ok}


def _restore_branch(project_dir: Path, branch: str) -> bool:
    """Go back to the branch the project was on before a fix ("HEAD" means detached)."""
    if not branch or branch == "HEAD":
        return True
    try:
        return _git(project_dir, "checkout", branch).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
