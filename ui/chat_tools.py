"""
Project-scoped tools for agentic chat in Code Conductor.

Provides filesystem, git, and code search tools that are sandboxed to
a project directory.  All path arguments are validated to prevent
directory-traversal attacks.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path

OLLAMA_BASE = os.environ.get("OLLAMA_BASE", "http://localhost:11434")

MAX_OUTPUT = 10_000          # max chars returned from run_command
MAX_DIFF   = 8_000           # max chars for git diff
MAX_SEARCH = 50              # max grep matches

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
             ".tox", ".mypy_cache", ".pytest_cache", "dist", "build"}


# ── Path validation ──────────────────────────────────────────────────────────

def _validate_path(relative: str, project_dir: str) -> str:
    """Resolve *relative* under *project_dir* and ensure it stays inside."""
    base = Path(project_dir).resolve()
    target = (base / relative).resolve()
    if not str(target).startswith(str(base)):
        raise ValueError(f"Path escapes project directory: {relative}")
    return str(target)


# ── Tool implementations ─────────────────────────────────────────────────────

def _read_file(args: dict, project_dir: str) -> str:
    path = _validate_path(args["path"], project_dir)
    if not os.path.isfile(path):
        return f"Error: file not found: {args['path']}"
    offset = int(args.get("offset", 0))
    limit = int(args.get("limit", 2000))
    with open(path, "r", errors="replace") as f:
        lines = f.readlines()
    total = len(lines)
    selected = lines[offset:offset + limit]
    numbered = []
    for i, line in enumerate(selected, start=offset + 1):
        numbered.append(f"{i:>5}  {line.rstrip()}")
    header = f"[{args['path']}] ({total} lines total)"
    if offset or limit < total:
        header += f" showing lines {offset + 1}-{min(offset + limit, total)}"
    return header + "\n" + "\n".join(numbered)


def _write_file(args: dict, project_dir: str) -> str:
    path = _validate_path(args["path"], project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    content = args["content"]
    with open(path, "w") as f:
        f.write(content)
    lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    return f"Wrote {args['path']} ({lines} lines)"


def _edit_file(args: dict, project_dir: str) -> str:
    path = _validate_path(args["path"], project_dir)
    if not os.path.isfile(path):
        return f"Error: file not found: {args['path']}"
    with open(path, "r") as f:
        content = f.read()
    old = args["old"]
    new = args["new"]
    count = content.count(old)
    if count == 0:
        return f"Error: old text not found in {args['path']}"
    if count > 1:
        return f"Error: old text matches {count} locations in {args['path']}. Provide more context to make it unique."
    content = content.replace(old, new, 1)
    with open(path, "w") as f:
        f.write(content)
    old_lines = old.count("\n") + 1
    new_lines = new.count("\n") + 1
    return f"Edited {args['path']} (replaced {old_lines} lines with {new_lines} lines)"


def _list_directory(args: dict, project_dir: str) -> str:
    rel = args.get("path", ".")
    path = _validate_path(rel, project_dir)
    if not os.path.isdir(path):
        return f"Error: directory not found: {rel}"
    recursive = args.get("recursive", False)
    max_depth = 3 if recursive else 1
    entries = []

    def _walk(dir_path: str, depth: int, prefix: str = ""):
        if depth > max_depth:
            return
        try:
            items = sorted(os.listdir(dir_path))
        except PermissionError:
            return
        for name in items:
            if name in SKIP_DIRS:
                continue
            full = os.path.join(dir_path, name)
            if os.path.isdir(full):
                entries.append(f"{prefix}{name}/")
                if depth < max_depth:
                    _walk(full, depth + 1, prefix + "  ")
            else:
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                if size < 1024:
                    sz = f"{size}B"
                elif size < 1024 * 1024:
                    sz = f"{size // 1024}K"
                else:
                    sz = f"{size // (1024 * 1024)}M"
                entries.append(f"{prefix}{name} ({sz})")

    _walk(path, 1)
    if not entries:
        return f"[{rel}] (empty directory)"
    return f"[{rel}]\n" + "\n".join(entries)


def _run_command(args: dict, project_dir: str) -> str:
    command = args["command"]
    timeout = min(int(args.get("timeout", 30)), 60)
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=project_dir,
        )
        output = ""
        if result.stdout:
            output += result.stdout
        if result.stderr:
            output += ("\n" if output else "") + result.stderr
        if not output:
            output = "(no output)"
        if len(output) > MAX_OUTPUT:
            output = output[:MAX_OUTPUT] + f"\n... (truncated at {MAX_OUTPUT} chars)"
        return f"[exit {result.returncode}]\n{output}"
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {timeout}s"
    except Exception as e:
        return f"Error running command: {e}"


def _git_status(args: dict, project_dir: str) -> str:
    try:
        branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, cwd=project_dir, timeout=5,
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True, text=True, cwd=project_dir, timeout=5,
        )
        branch_name = branch.stdout.strip() or "(detached)"
        lines = status.stdout.strip().split("\n") if status.stdout.strip() else []
        modified, staged, untracked = [], [], []
        for line in lines:
            if not line:
                continue
            x, y = line[0], line[1]
            path = line[3:]
            if x == "?" and y == "?":
                untracked.append(path)
            elif x != " " and x != "?":
                staged.append(path)
            if y != " " and y != "?":
                modified.append(path)
        parts = [f"Branch: {branch_name}"]
        if staged:
            parts.append(f"Staged ({len(staged)}): {', '.join(staged)}")
        if modified:
            parts.append(f"Modified ({len(modified)}): {', '.join(modified)}")
        if untracked:
            parts.append(f"Untracked ({len(untracked)}): {', '.join(untracked)}")
        if not staged and not modified and not untracked:
            parts.append("Working tree clean")
        return "\n".join(parts)
    except Exception as e:
        return f"Error: {e}"


def _git_diff(args: dict, project_dir: str) -> str:
    cmd = ["git", "diff"]
    if args.get("staged"):
        cmd.append("--cached")
    ref = args.get("ref")
    if ref:
        cmd.append(ref)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, cwd=project_dir, timeout=10,
        )
        diff = result.stdout.strip()
        if not diff:
            return "No changes."
        if len(diff) > MAX_DIFF:
            diff = diff[:MAX_DIFF] + f"\n... (truncated at {MAX_DIFF} chars)"
        return diff
    except Exception as e:
        return f"Error: {e}"


def _git_commit(args: dict, project_dir: str) -> str:
    message = args["message"]
    files = args.get("files")
    try:
        if files:
            for f in files:
                _validate_path(f, project_dir)
            subprocess.run(
                ["git", "add"] + files,
                capture_output=True, text=True, cwd=project_dir, timeout=10,
            )
        else:
            subprocess.run(
                ["git", "add", "-A"],
                capture_output=True, text=True, cwd=project_dir, timeout=10,
            )
        result = subprocess.run(
            ["git", "commit", "-m", message],
            capture_output=True, text=True, cwd=project_dir, timeout=15,
        )
        output = result.stdout.strip()
        if result.returncode != 0:
            err = result.stderr.strip() or result.stdout.strip()
            return f"Commit failed: {err}"
        return output or "Committed successfully."
    except Exception as e:
        return f"Error: {e}"


def _search_code(args: dict, project_dir: str) -> str:
    pattern = args["pattern"]
    file_glob = args.get("glob", "")
    cmd = ["grep", "-rn", "--include=*", pattern, "."]
    if file_glob:
        cmd = ["grep", "-rn", f"--include={file_glob}", pattern, "."]
    # Exclude common dirs
    for d in SKIP_DIRS:
        cmd.insert(-2, f"--exclude-dir={d}")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            cwd=project_dir, timeout=15,
        )
        lines = result.stdout.strip().split("\n") if result.stdout.strip() else []
        if not lines or lines == [""]:
            return f"No matches for: {pattern}"
        if len(lines) > MAX_SEARCH:
            lines = lines[:MAX_SEARCH]
            lines.append(f"... ({MAX_SEARCH} match limit reached)")
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"


# ── Tool registry ────────────────────────────────────────────────────────────

_TOOL_MAP = {
    "read_file": _read_file,
    "write_file": _write_file,
    "edit_file": _edit_file,
    "list_directory": _list_directory,
    "run_command": _run_command,
    "git_status": _git_status,
    "git_diff": _git_diff,
    "git_commit": _git_commit,
    "search_code": _search_code,
}

TOOL_DEFS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a file with line numbers. Use offset/limit for large files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to the file"},
                    "offset": {"type": "integer", "description": "Line offset to start reading from (0-based, default 0)"},
                    "limit": {"type": "integer", "description": "Max number of lines to read (default 2000)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file with the given content. Creates parent directories automatically.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to the file"},
                    "content": {"type": "string", "description": "Full content to write to the file"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Edit a file by replacing an exact match of 'old' text with 'new' text. The old text must match exactly once.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to the file"},
                    "old": {"type": "string", "description": "Exact text to find (must match exactly once)"},
                    "new": {"type": "string", "description": "Text to replace it with"},
                },
                "required": ["path", "old", "new"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List files and directories with sizes. Set recursive=true to go up to 3 levels deep.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to list (default: project root)"},
                    "recursive": {"type": "boolean", "description": "List recursively up to 3 levels (default false)"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command in the project directory. 30 second timeout by default, max 60s.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 30, max 60)"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_status",
            "description": "Show the current branch and lists modified, staged, and untracked files.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": "Show uncommitted changes. Use staged=true for staged changes only. Optionally compare against a ref.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "Git ref to diff against (e.g. HEAD~1, main)"},
                    "staged": {"type": "boolean", "description": "Show only staged changes (default false)"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_commit",
            "description": "Stage files and create a git commit. If no files specified, stages all changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Commit message"},
                    "files": {"type": "array", "items": {"type": "string"}, "description": "Specific files to stage (default: all)"},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "Search for a pattern across project files using grep. Returns up to 50 matches.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Search pattern (grep regex)"},
                    "glob": {"type": "string", "description": "File glob filter (e.g. '*.py', '*.js')"},
                },
                "required": ["pattern"],
            },
        },
    },
]


def execute_tool(name: str, args: dict, project_dir: str) -> str:
    """Execute a tool by name and return the result string."""
    func = _TOOL_MAP.get(name)
    if not func:
        return f"Error: unknown tool '{name}'"
    try:
        return func(args, project_dir)
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error executing {name}: {e}"


# ── Capability detection ─────────────────────────────────────────────────────

def model_supports_tools(model_name: str) -> bool:
    """Query Ollama /api/show to check if a model supports tool calling."""
    try:
        req_data = json.dumps({"model": model_name}).encode()
        req = urllib.request.Request(
            f"{OLLAMA_BASE}/api/show",
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        # Ollama returns capabilities in model_info or details
        # Check for "tools" in the template or capabilities
        template = data.get("template", "")
        model_info = data.get("model_info", {})
        # Some models expose capabilities list
        caps = data.get("capabilities", [])
        if "tools" in caps:
            return True
        # Check template for tool-call markers
        if "{{- range .ToolCalls }}" in template or "<tool_call>" in template:
            return True
        # Check model_info for tool support indicators
        for key, val in model_info.items():
            if "tool" in str(key).lower() and val:
                return True
        return False
    except Exception:
        return False
