"""Project tools for Code's coding chat: read, search, edit, git, and (opt-in) commands.

These live in their own registry, PROJECT_TOOLS, not the global one, so they're only offered
in chats that belong to a project (see project_toolbox), never on the Ollama-compatible API
or in ordinary chats. Every path goes through resolve_inside, so "..", absolute paths, and
symlinks can't leave the project.
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..tools.base import REGISTRY, Tool, ToolBox, ToolContext, tool
from . import paths

PROJECT_TOOLS: dict[str, Tool] = {}

COMMAND_TIMEOUT = 60  # seconds
MAX_OUTPUT = 10_000  # characters of command or diff output given to the model
MAX_READ_CHARS = 50_000
MAX_WRITE_CHARS = 1_000_000
MAX_SEARCH_MATCHES = 100
MAX_SEARCH_FILE_BYTES = 1_000_000
MAX_LISTED = 500
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache"}
SKIP_DIRS |= {".pytest_cache", ".ruff_cache", "dist", "build"}
# Only these variables reach commands and git: no tokens, keys, or Hooty settings.
_SAFE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SHELL")


@dataclass
class ProjectToolContext(ToolContext):
    """The usual tool context plus the project folder and the chat's command switch."""

    project_dir: Path = Path()
    allow_commands: bool = False


class ProjectPathError(ValueError):
    pass


def _resolve(ctx: ProjectToolContext, path: str, allow_root: bool = False) -> Path:
    """A path from the model, inside the project (".", "" or "/" mean the root if allowed)."""
    path = (path or "").strip()
    if path in ("", ".", "./", "/") and allow_root:
        return ctx.project_dir.resolve()
    try:
        return paths.resolve_inside(ctx.project_dir, path)
    except paths.UnsafePathError as e:
        raise ProjectPathError(f"Error: '{path}' is outside the project") from e


def _relative(ctx: ProjectToolContext, path: Path) -> str:
    return str(path.relative_to(ctx.project_dir.resolve())) or "."


def _in_git_dir(ctx: ProjectToolContext, path: Path) -> bool:
    return ".git" in path.relative_to(ctx.project_dir.resolve()).parts


def _cap(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (cut at {limit} of {len(text)} characters)"


def safe_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in _SAFE_ENV if key in os.environ}
    env.update({"TERM": "dumb", "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat", "GIT_PAGER": "cat"})
    return env


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return b"\0" in f.read(8192)
    except OSError:
        return True


def _commands_on(ctx: ToolContext) -> bool:
    return bool(getattr(ctx, "allow_commands", False))


# ── Files ────────────────────────────────────────────────────────────


@tool(
    "Read a file in the project, with line numbers. Paths are relative to the project root. "
    "Use start_line and max_lines for big files.",
    params={
        "path": {"type": "string", "description": "File path relative to the project root"},
        "start_line": {"type": "integer", "description": "First line to show (default 1)"},
        "max_lines": {"type": "integer", "description": "How many lines (default 400)"},
    },
    required=("path",),
    registry=PROJECT_TOOLS,
)
def read_file(ctx: ProjectToolContext, path: str, start_line: int = 1, max_lines: int = 400) -> str:
    try:
        target = _resolve(ctx, path)
    except ProjectPathError as e:
        return str(e)
    if not target.is_file():
        return f"Error: file not found: {path}"
    if _is_binary(target):
        return f"Error: {path} is a binary file"
    try:
        lines = target.read_text(errors="replace").splitlines()
    except OSError as e:
        return f"Error reading {path}: {e}"
    start = max(1, start_line or 1)
    count = max(1, min(max_lines or 400, 2000))
    shown = lines[start - 1 : start - 1 + count]
    header = f"[{_relative(ctx, target)}] ({len(lines)} lines)"
    if start > 1 or len(shown) < len(lines):
        header += f", lines {start}-{start + len(shown) - 1}"
    body = "\n".join(f"{n:>5}  {line}" for n, line in enumerate(shown, start))
    return _cap(f"{header}\n{body}", MAX_READ_CHARS)


@tool(
    "List the files and folders in a project folder (the root if no path is given).",
    params={
        "path": {"type": "string", "description": "Folder relative to the project root"},
        "recursive": {"type": "boolean", "description": "Go up to 3 levels deep"},
    },
    registry=PROJECT_TOOLS,
)
def list_directory(ctx: ProjectToolContext, path: str = ".", recursive: bool = False) -> str:
    try:
        target = _resolve(ctx, path, allow_root=True)
    except ProjectPathError as e:
        return str(e)
    if not target.is_dir():
        return f"Error: folder not found: {path}"
    root = ctx.project_dir.resolve()
    entries: list[str] = []

    def walk(folder: Path, depth: int) -> None:
        try:
            items = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for item in items:
            if len(entries) >= MAX_LISTED:
                return
            if item.name in SKIP_DIRS:
                continue
            indent = "  " * depth
            if item.is_symlink():
                inside = item.resolve().is_relative_to(root)
                entries.append(f"{indent}{item.name} -> {'(link)' if inside else '(outside)'}")
            elif item.is_dir():
                entries.append(f"{indent}{item.name}/")
                if recursive and depth < 2:
                    walk(item, depth + 1)
            else:
                entries.append(f"{indent}{item.name} ({_size(item)})")

    walk(target, 0)
    if not entries:
        return f"[{_relative(ctx, target)}] (empty)"
    more = "\n... (more entries not shown)" if len(entries) >= MAX_LISTED else ""
    return f"[{_relative(ctx, target)}]\n" + "\n".join(entries) + more


def _size(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return "?"
    if size < 1024:
        return f"{size} B"
    return f"{size // 1024} KB" if size < 1024 * 1024 else f"{size // (1024 * 1024)} MB"


@tool(
    "Search the project's files for text (case-sensitive; set regex to true for a regular "
    "expression). Returns file:line: text for each match.",
    params={
        "pattern": {"type": "string", "description": "Text or regular expression to find"},
        "path": {"type": "string", "description": "Folder to search (default: whole project)"},
        "glob": {"type": "string", "description": "Only files matching this, e.g. *.py"},
        "regex": {"type": "boolean", "description": "Treat pattern as a regular expression"},
    },
    required=("pattern",),
    registry=PROJECT_TOOLS,
)
def search_code(
    ctx: ProjectToolContext, pattern: str, path: str = ".", glob: str = "", regex: bool = False
) -> str:
    if not pattern:
        return "Error: give a pattern to search for"
    try:
        target = _resolve(ctx, path, allow_root=True)
        matcher = re.compile(pattern if regex else re.escape(pattern))
    except ProjectPathError as e:
        return str(e)
    except re.error as e:
        return f"Error: invalid regular expression: {e}"
    root = ctx.project_dir.resolve()
    files = [target] if target.is_file() else _walk_files(target)
    matches: list[str] = []
    for file in files:
        if glob and not file.match(glob):
            continue
        real = file.resolve()
        if not real.is_relative_to(root) or not real.is_file():
            continue  # a symlink pointing out of the project
        try:
            if real.stat().st_size > MAX_SEARCH_FILE_BYTES or _is_binary(real):
                continue
            text = real.read_text(errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if matcher.search(line):
                matches.append(f"{_relative(ctx, file)}:{number}: {line.strip()[:200]}")
                if len(matches) >= MAX_SEARCH_MATCHES:
                    matches.append(f"... (stopped at {MAX_SEARCH_MATCHES} matches)")
                    return "\n".join(matches)
    return "\n".join(matches) if matches else f"No matches for {pattern!r}"


def _walk_files(folder: Path):
    for current, dirs, names in os.walk(folder):  # doesn't follow symlinked folders
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            yield Path(current) / name


@tool(
    "Create or overwrite a file in the project with the given content. Creates folders "
    "as needed. Prefer edit_file for small changes to existing files.",
    params={
        "path": {"type": "string", "description": "File path relative to the project root"},
        "content": {"type": "string", "description": "The whole new content of the file"},
    },
    required=("path", "content"),
    registry=PROJECT_TOOLS,
)
def write_file(ctx: ProjectToolContext, path: str, content: str) -> str:
    try:
        target = _resolve(ctx, path)
    except ProjectPathError as e:
        return str(e)
    if _in_git_dir(ctx, target):
        return "Error: files inside .git can't be written"
    if len(content) > MAX_WRITE_CHARS:
        return f"Error: content is too long (max {MAX_WRITE_CHARS} characters)"
    if target.is_dir():
        return f"Error: {path} is a folder"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    except OSError as e:
        return f"Error writing {path}: {e}"
    return f"Wrote {_relative(ctx, target)} ({len(content.splitlines())} lines)"


@tool(
    "Edit a project file by replacing an exact piece of text. old_string must appear exactly "
    "once (include surrounding lines to make it unique), unless replace_all is true.",
    params={
        "path": {"type": "string", "description": "File path relative to the project root"},
        "old_string": {"type": "string", "description": "Exact text to replace"},
        "new_string": {"type": "string", "description": "Text to put in its place"},
        "replace_all": {"type": "boolean", "description": "Replace every occurrence"},
    },
    required=("path", "old_string", "new_string"),
    registry=PROJECT_TOOLS,
)
def edit_file(
    ctx: ProjectToolContext,
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> str:
    try:
        target = _resolve(ctx, path)
    except ProjectPathError as e:
        return str(e)
    if _in_git_dir(ctx, target):
        return "Error: files inside .git can't be edited"
    if not target.is_file():
        return f"Error: file not found: {path}"
    if not old_string:
        return "Error: old_string is empty"
    try:
        text = target.read_text()
    except (OSError, UnicodeDecodeError) as e:
        return f"Error reading {path}: {e}"
    count = text.count(old_string)
    if count == 0:
        return f"Error: old_string not found in {path}"
    if count > 1 and not replace_all:
        return f"Error: old_string appears {count} times in {path}. Add context to make it unique."
    updated = (
        text.replace(old_string, new_string)
        if replace_all
        else text.replace(old_string, new_string, 1)
    )
    if len(updated) > MAX_WRITE_CHARS:
        return f"Error: the file would be too long (max {MAX_WRITE_CHARS} characters)"
    try:
        target.write_text(updated)
    except OSError as e:
        return f"Error writing {path}: {e}"
    return f"Edited {_relative(ctx, target)} ({count if replace_all else 1} replacement(s))"


# ── Git (local only: nothing here pushes) ────────────────────────────


def _git(ctx: ProjectToolContext, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    # Hooks are switched off: they're programs in the repo and would run without asking.
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat", *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=ctx.project_dir.resolve(),
        timeout=timeout,
        env=safe_env(),
        stdin=subprocess.DEVNULL,
    )


def _git_output(ctx: ProjectToolContext, *args: str) -> str:
    try:
        result = _git(ctx, *args)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Error running git: {e}"
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        return f"Error (git exit {result.returncode}): {_cap(output)}"
    return _cap(output)


@tool(
    "Show the project's git branch and changed, staged, and untracked files.",
    registry=PROJECT_TOOLS,
)
def git_status(ctx: ProjectToolContext) -> str:
    output = _git_output(ctx, "status", "--short", "--branch")
    return output or "Working tree clean"


@tool(
    "Show the project's uncommitted changes as a diff (or only staged changes).",
    params={
        "staged": {"type": "boolean", "description": "Only staged changes"},
        "path": {"type": "string", "description": "Only this file or folder"},
    },
    registry=PROJECT_TOOLS,
)
def git_diff(ctx: ProjectToolContext, staged: bool = False, path: str = "") -> str:
    args = ["diff", "--no-color", "--no-ext-diff"]
    if staged:
        args.append("--cached")
    if path:
        try:
            target = _resolve(ctx, path, allow_root=True)
        except ProjectPathError as e:
            return str(e)
        args += ["--", _relative(ctx, target)]  # after "--", so it can't be an option
    return _git_output(ctx, *args) or "No changes."


@tool(
    "Commit changes to the project's current branch (locally; it never pushes). Commits "
    "every change unless files are given.",
    params={
        "message": {"type": "string", "description": "The commit message"},
        "files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Only commit these files (relative paths)",
        },
    },
    required=("message",),
    registry=PROJECT_TOOLS,
)
def git_commit(ctx: ProjectToolContext, message: str, files: list | None = None) -> str:
    message = (message or "").strip()
    if not message:
        return "Error: a commit message is required"
    if files:
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            return "Error: files must be a list of paths"
        try:
            relative = [_relative(ctx, _resolve(ctx, f)) for f in files]
        except ProjectPathError as e:
            return str(e)
        added = _git_output(ctx, "add", "--", *relative)
    else:
        added = _git_output(ctx, "add", "--all")
    if added.startswith("Error"):
        return added
    return _git_output(ctx, "commit", "--no-verify", "-m", message)


# ── Commands (off unless the chat's "Allow commands" switch is on) ───


@tool(
    "Run a program in the project folder, e.g. `pytest -q` or `npm test`. No shell: pipes, "
    "redirects, and && don't work. Times out after 60 seconds.",
    params={"command": {"type": "string", "description": "The command line to run"}},
    required=("command",),
    enabled_if=_commands_on,
    registry=PROJECT_TOOLS,
)
def run_command(ctx: ProjectToolContext, command: str) -> str:
    if not ctx.allow_commands:  # checked again, in case the tool list was stale
        return "Error: commands are off for this chat"
    try:
        args = shlex.split(command or "")
    except ValueError as e:
        return f"Error: could not parse the command: {e}"
    if not args:
        return "Error: empty command"
    try:
        process = subprocess.Popen(
            args,
            cwd=ctx.project_dir.resolve(),
            env=safe_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,  # its own process group, so a timeout stops its children
        )
    except OSError as e:
        return f"Error: could not run {args[0]}: {e}"
    try:
        output, _ = process.communicate(timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_group(process)
        output, _ = process.communicate()
        return f"[timed out after {COMMAND_TIMEOUT}s]\n{_cap(output or '')}"
    return f"[exit {process.returncode}]\n{_cap(output or '') or '(no output)'}"


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


# ── Building the per-chat toolbox ────────────────────────────────────


def project_toolbox(base: ToolContext, project_dir: Path, allow_commands: bool) -> ToolBox:
    """The normal tools plus the project tools (which win on a name clash, e.g. read_file)."""
    ctx = ProjectToolContext(
        base.settings,
        base.memory,
        base.knowledge,
        project_dir=project_dir,
        allow_commands=allow_commands,
    )
    return ToolBox(ctx, {**REGISTRY, **PROJECT_TOOLS})


def project_prompt(account: str, project: str, context: str, allow_commands: bool) -> str:
    """What the model is told in a project chat."""
    parts = [
        f"You are a coding assistant working in the project {account}/{project}.",
        "Use your tools to act, not just to advise: list_directory, read_file, and "
        "search_code to look around; edit_file and write_file to change code; git_status, "
        "git_diff, and git_commit for git (commits stay local). Paths are relative to the "
        "project root. Read a file before editing it.",
    ]
    if allow_commands:
        parts.append("run_command runs a program in the project (no shell, 60s limit).")
    else:
        parts.append("Running commands is off for this chat; the user can turn it on.")
    if context:
        parts.append(f"Project notes (CLAUDE.md):\n{context}")
    return "\n".join(parts)
