"""Tools — web search, datetime, calculate, read_webpage, local files for hooty-ai."""

from __future__ import annotations

import ast
import contextlib
import json
import logging
import math
import operator
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import rules
from config import (
    BRAVE_API_KEY,
    MAX_MEMORIES,
    MEMORY_FILE,
    PYTHON_OUTPUT_CAP,
    PYTHON_TIMEOUT,
    SEARCH_TIMEOUT,
)

log = logging.getLogger(__name__)

# ── Optional dependencies ─────────────────────────────────────────
try:
    from duckduckgo_search import DDGS as _DDGS

    _DDG_AVAILABLE = True
except ImportError:
    _DDG_AVAILABLE = False

try:
    import trafilatura

    _TRAFILATURA = True
except ImportError:
    _TRAFILATURA = False


# ── Ollama-format tool definitions ────────────────────────────────

TOOL_DEFS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web for current information. Use for questions about "
                "recent events, facts, news, prices, or anything needing up-to-date info."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query",
                    },
                    "num_results": {
                        "type": "integer",
                        "description": "Number of results (default 5, max 10)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_datetime",
            "description": "Get the current date, time, and timezone.",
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
            "name": "calculate",
            "description": (
                "Evaluate a mathematical expression safely. Supports arithmetic "
                "(+, -, *, /, **, %), parentheses, and math functions "
                "(sqrt, sin, cos, tan, log, abs, round, pi, e). "
                "Example: 'sqrt(144) + 3 * (7 - 2)'"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "The mathematical expression to evaluate",
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": (
                "Fetch a webpage URL and extract its readable text content. "
                "Use when the user shares a URL and wants to know what it says, "
                "or to get details from a specific page."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL to fetch and extract content from",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Max characters to return (default 5000)",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read the contents of a local file. Only files within allowed "
                "directories can be read. Use when the user asks about a file "
                "on their machine."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to the file (absolute or ~/relative)",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Max characters to return (default 5000)",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": (
                "List files and directories at a given path. Only allowed "
                "directories can be listed. Shows name, type, and size."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory path to list (absolute or ~/relative)",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_store",
            "description": (
                "Save something to persistent memory so you can recall it later. "
                "Use when the user tells you to remember a preference, fact, or detail. "
                "If a memory with the same key exists, it will be updated."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": (
                            "Short label for the memory "
                            "(e.g. 'preferred_units', 'dog_name', 'work_schedule')"
                        ),
                    },
                    "value": {
                        "type": "string",
                        "description": "The information to remember",
                    },
                },
                "required": ["key", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_search",
            "description": (
                "Search your persistent memory for stored information. "
                "Use when you need to recall something the user previously asked you to remember, "
                "or when context about user preferences would be helpful."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search term to find in memory keys and values",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_delete",
            "description": (
                "Delete a memory entry by its key. Use when the user asks you to "
                "forget something or when information is no longer relevant."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "The key of the memory to delete",
                    },
                },
                "required": ["key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "python_execute",
            "description": (
                "Execute Python code in a sandboxed subprocess with a 10-second "
                "timeout. Use for calculations, data processing, demonstrations, "
                "or when the user asks to write and run code. Standard library is "
                "available. Output is captured from stdout/stderr."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The Python code to execute",
                    },
                },
                "required": ["code"],
            },
        },
    },
]


# ── Tool implementations ──────────────────────────────────────────


def web_search(query: str, num_results: int = 5) -> str:
    """Run a web search via Brave (primary) or DuckDuckGo (fallback)."""
    num_results = max(1, min(num_results or 5, 10))

    results = _brave_search(query, num_results)
    source = "Brave Search"
    if results is None:
        results = _ddg_search(query, num_results)
        source = "DuckDuckGo"
    if results is None:
        return (
            "[Web search unavailable. Neither Brave Search API nor DuckDuckGo "
            "are configured/working.]"
        )
    if not results:
        return f'[No results found for: "{query}"]'

    lines = [f'Web search results for "{query}" (via {source}):\n']
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   URL: {r['url']}")
        lines.append(f"   {r['snippet']}")
        lines.append("")
    return "\n".join(lines)


def get_current_datetime() -> str:
    """Return current date, time, and timezone."""
    now = datetime.now().astimezone()
    return json.dumps(
        {
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "day_of_week": now.strftime("%A"),
            "timezone": str(now.tzinfo),
            "iso": now.isoformat(),
        }
    )


def calculate(expression: str) -> str:
    """Safely evaluate a mathematical expression using AST parsing."""
    expression = expression.strip()
    if not expression:
        return "Error: empty expression"
    try:
        tree = ast.parse(expression, mode="eval")
        result = _safe_eval(tree)
        if isinstance(result, float) and result == int(result) and abs(result) < 1e15:
            result = int(result)
        return f"{expression} = {result}"
    except (ArithmeticError, ValueError, TypeError, SyntaxError, RecursionError) as e:
        return f"Error evaluating '{expression}': {e}"


def read_webpage(url: str, max_chars: int = 5000) -> str:
    """Fetch a URL and extract readable text content."""
    max_chars = max(500, min(max_chars or 5000, 10000))

    if not url or not url.startswith(("http://", "https://")):
        return f"[Invalid URL: {url}]"

    if _TRAFILATURA:
        try:
            downloaded = trafilatura.fetch_url(url)
            if not downloaded:
                return f"[Could not fetch URL: {url}]"
            text = trafilatura.extract(
                downloaded,
                include_comments=False,
                include_tables=True,
                no_fallback=False,
            )
            if text:
                text = text[:max_chars]
                return f"Content from {url}:\n\n{text}"
            return f"[No readable content extracted from: {url}]"
        except Exception as e:  # noqa: BLE001 - third-party parser; fall back to a raw fetch
            log.warning("trafilatura failed for %s: %s", url, e)

    # Fallback: raw fetch with basic cleanup
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (hooty-ai)"},
        )
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        # Strip HTML tags as a rough fallback
        text = re.sub(r"<[^>]+>", " ", raw)
        text = re.sub(r"\s+", " ", text).strip()
        text = text[:max_chars]
        return f"Content from {url} (raw extract):\n\n{text}"
    except (OSError, ValueError) as e:
        return f"[Failed to fetch URL: {url} — {e}]"


# ── Path validation for local file access ────────────────────────

_DEFAULT_ALLOWED_PATHS = [
    "~/Documents",
    "~/Desktop",
    "~/Downloads",
]

# Binary/unreadable extensions to skip
_BINARY_EXTENSIONS = {
    ".exe",
    ".bin",
    ".dll",
    ".so",
    ".dylib",
    ".o",
    ".a",
    ".zip",
    ".gz",
    ".tar",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".ico",
    ".webp",
    ".svg",
    ".mp3",
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".wav",
    ".flac",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pyc",
    ".class",
    ".wasm",
}


def _get_allowed_paths() -> list[Path]:
    """Get the list of allowed paths from rules config."""
    cfg = rules.get()
    file_cfg = cfg.get("files", {})
    raw_paths = file_cfg.get("allowed_paths", _DEFAULT_ALLOWED_PATHS)
    resolved = []
    for p in raw_paths:
        expanded = Path(os.path.expanduser(p)).resolve()
        if expanded.exists():
            resolved.append(expanded)
    return resolved


def _validate_path(path_str: str) -> tuple[Path | None, str | None]:
    """
    Validate and resolve a path. Returns (resolved_path, error_message).
    If valid, error is None. If invalid, path is None.
    """
    if not path_str:
        return None, "No path provided"

    expanded = Path(os.path.expanduser(path_str)).resolve()
    allowed = _get_allowed_paths()

    if not allowed:
        return None, (
            "No allowed file paths configured. Add 'files.allowed_paths' "
            "to rules.yaml (e.g. ['~/Documents', '~/Desktop'])"
        )

    # Check if the resolved path is under any allowed directory
    for allowed_dir in allowed:
        try:
            expanded.relative_to(allowed_dir)
            return expanded, None
        except ValueError:
            continue

    allowed_strs = [str(p) for p in allowed]
    return None, f"Path '{path_str}' is outside allowed directories: {', '.join(allowed_strs)}"


def read_file(path: str, max_chars: int = 5000) -> str:
    """Read a local file's contents within allowed directories."""
    max_chars = max(500, min(max_chars or 5000, 50000))

    resolved, error = _validate_path(path)
    if error:
        return f"[{error}]"

    if not resolved.exists():
        return f"[File not found: {path}]"
    if not resolved.is_file():
        return f"[Not a file: {path} (use list_files for directories)]"

    # Check for binary files
    if resolved.suffix.lower() in _BINARY_EXTENSIONS:
        size = resolved.stat().st_size
        return f"[Binary file: {resolved.name} ({_format_size(size)}) — cannot display contents]"

    try:
        text = resolved.read_text(errors="replace")
    except PermissionError:
        return f"[Permission denied: {path}]"
    except OSError as e:
        return f"[Error reading {path}: {e}]"

    if len(text) > max_chars:
        return (
            f"Contents of {resolved.name} (first {max_chars} chars of {len(text)}):"
            f"\n\n{text[:max_chars]}\n\n[...truncated]"
        )
    return f"Contents of {resolved.name}:\n\n{text}"


def list_files(path: str) -> str:
    """List files and directories at a given path within allowed directories."""
    resolved, error = _validate_path(path)
    if error:
        return f"[{error}]"

    if not resolved.exists():
        return f"[Directory not found: {path}]"
    if not resolved.is_dir():
        return f"[Not a directory: {path} (use read_file for files)]"

    try:
        entries = sorted(resolved.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError:
        return f"[Permission denied: {path}]"

    if not entries:
        return f"Directory {resolved.name}/ is empty."

    lines = [f"Contents of {resolved}/ ({len(entries)} items):\n"]
    for entry in entries[:100]:  # cap at 100 entries
        try:
            st = entry.stat()
            if entry.is_dir():
                lines.append(f"  {entry.name}/")
            else:
                size = _format_size(st.st_size)
                lines.append(f"  {entry.name}  ({size})")
        except (PermissionError, OSError):
            lines.append(f"  {entry.name}  [access denied]")

    if len(entries) > 100:
        lines.append(f"\n  ... and {len(entries) - 100} more items")

    return "\n".join(lines)


def _format_size(size_bytes: int) -> str:
    """Format bytes as human-readable size."""
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size_bytes) < 1024:
            if unit == "B":
                return f"{size_bytes} {unit}"
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


# ── Persistent memory ─────────────────────────────────────────────


def _load_memories() -> list[dict]:
    """Load memories from JSON file."""
    if not MEMORY_FILE.exists():
        return []
    try:
        return json.loads(MEMORY_FILE.read_text()) or []
    except (OSError, ValueError) as e:
        log.warning("Failed to load memory.json: %s", e)
        return []


def _save_memories(memories: list[dict]) -> None:
    """Save memories to JSON file."""
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_FILE.write_text(json.dumps(memories, indent=2))


def memory_store(key: str, value: str) -> str:
    """Store or update a memory entry."""
    key = key.strip()
    value = value.strip()
    if not key:
        return "[Error: memory key cannot be empty]"
    if not value:
        return "[Error: memory value cannot be empty]"

    memories = _load_memories()
    now = datetime.now().astimezone().isoformat()

    # Update existing or add new
    for mem in memories:
        if mem["key"].lower() == key.lower():
            old_value = mem["value"]
            mem["value"] = value
            mem["updated_at"] = now
            _save_memories(memories)
            log.info("Memory updated: %s", key)
            return f"Updated memory '{key}' (was: {old_value})"

    if len(memories) >= MAX_MEMORIES:
        return f"[Memory full ({MAX_MEMORIES} entries). Delete some entries first.]"

    memories.append(
        {
            "key": key,
            "value": value,
            "created_at": now,
            "updated_at": now,
        }
    )
    _save_memories(memories)
    log.info("Memory stored: %s", key)
    return f"Remembered '{key}': {value}"


def memory_search(query: str) -> str:
    """Search memories by keyword. Tokenizes query for flexible matching."""
    memories = _load_memories()
    if not memories:
        return "[No memories stored yet.]"

    query_lower = query.strip().lower()
    if not query_lower:
        return _format_memories(memories)

    # Tokenize query into words, match any word against key or value
    words = re.findall(r"[a-z0-9]+", query_lower)
    if not words:
        return _format_memories(memories)

    matches = []
    for mem in memories:
        key_lower = mem["key"].lower()
        value_lower = mem["value"].lower()
        combined = f"{key_lower} {value_lower}"
        if any(w in combined for w in words):
            matches.append(mem)

    if not matches:
        keys = ", ".join(m["key"] for m in memories)
        return f"[No memories matching '{query}'. Stored keys: {keys}]"

    return _format_memories(matches)


def memory_delete(key: str) -> str:
    """Delete a memory entry by key."""
    key = key.strip()
    memories = _load_memories()

    for i, mem in enumerate(memories):
        if mem["key"].lower() == key.lower():
            removed = memories.pop(i)
            _save_memories(memories)
            log.info("Memory deleted: %s", key)
            return f"Forgot '{removed['key']}': {removed['value']}"

    return f"[No memory found with key '{key}'.]"


def memory_get_all() -> list[dict]:
    """Return all memories (for injection into context)."""
    return _load_memories()


def _format_memories(memories: list[dict]) -> str:
    """Format memory entries for display."""
    lines = [f"Stored memories ({len(memories)} entries):\n"]
    for mem in memories:
        lines.append(f"- {mem['key']}: {mem['value']}")
    return "\n".join(lines)


# ── Sandboxed Python execution ────────────────────────────────────

# Modules blocked inside the sandbox
_BLOCKED_MODULES = {
    "os",
    "subprocess",
    "shutil",
    "pathlib",
    "glob",
    "socket",
    "http",
    "urllib",
    "requests",
    "httpx",
    "ftplib",
    "smtplib",
    "telnetlib",
    "ctypes",
    "importlib",
    "runpy",
    "signal",
    "multiprocessing",
    "threading",
    "webbrowser",
    "antigravity",
}

# Sandbox wrapper that blocks dangerous imports
_SANDBOX_PREFIX = """
import builtins as _builtins
_original_import = _builtins.__import__
def _safe_import(name, *args, _blocked={blocked}, _orig=_builtins.__import__, **kwargs):
    top = name.split(".")[0]
    if top in _blocked:
        raise ImportError(f"Module '{{name}}' is not available in the sandbox")
    return _orig(name, *args, **kwargs)
_builtins.__import__ = _safe_import
del _builtins, _original_import, _safe_import
"""


def _set_sandbox_limits():
    """Set resource limits for the subprocess (Unix only)."""
    try:
        import resource

        # CPU time: 10 seconds hard limit
        resource.setrlimit(resource.RLIMIT_CPU, (PYTHON_TIMEOUT, PYTHON_TIMEOUT))
        # Max file size: 1MB (prevent writing huge files)
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
        # Max child processes: 0 (prevent fork bombs)
        with contextlib.suppress(ValueError, AttributeError):  # not on all platforms
            resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
    except ImportError:
        pass  # resource module not available (Windows)


def python_execute(code: str) -> str:
    """Execute Python code in a sandboxed subprocess."""
    if not code.strip():
        return "Error: empty code"

    # Prepend sandbox import blocker
    sandbox_code = _SANDBOX_PREFIX.format(blocked=repr(_BLOCKED_MODULES)) + code

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(sandbox_code)
        tmp_path = f.name

    try:
        env = {
            "PATH": "/usr/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": tempfile.gettempdir(),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        result = subprocess.run(
            [sys.executable, tmp_path],
            capture_output=True,
            text=True,
            timeout=PYTHON_TIMEOUT,
            env=env,
            cwd=tempfile.gettempdir(),
            preexec_fn=_set_sandbox_limits,
        )

        stdout = result.stdout[:PYTHON_OUTPUT_CAP] if result.stdout else ""
        stderr = result.stderr[:PYTHON_OUTPUT_CAP] if result.stderr else ""

        parts = []
        if stdout:
            parts.append(f"Output:\n{stdout}")
        if stderr:
            parts.append(f"Errors:\n{stderr}")
        if result.returncode != 0:
            parts.append(f"Exit code: {result.returncode}")
        if not parts:
            parts.append("(no output)")

        return "\n".join(parts)

    except subprocess.TimeoutExpired:
        return f"Error: Code execution timed out after {PYTHON_TIMEOUT} seconds"
    except OSError as e:
        return f"Error executing code: {e}"
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)


def python_enabled() -> bool:
    """Whether the opt-in python_execute tool is turned on in rules.yaml."""
    return bool(rules.get().get("python", {}).get("enabled", False))


def get_tool_defs() -> list[dict]:
    """Return the tool definitions to offer the model, minus any disabled tools."""
    if python_enabled():
        return TOOL_DEFS
    return [t for t in TOOL_DEFS if t["function"]["name"] != "python_execute"]


def execute_tool(name: str, args: dict) -> str:
    """Dispatch a tool call by name. Returns the result string."""
    if name == "web_search":
        return web_search(
            query=args.get("query", ""),
            num_results=args.get("num_results", 5),
        )
    if name == "get_current_datetime":
        return get_current_datetime()
    if name == "calculate":
        return calculate(expression=args.get("expression", ""))
    if name == "read_webpage":
        return read_webpage(
            url=args.get("url", ""),
            max_chars=args.get("max_chars", 5000),
        )
    if name == "read_file":
        return read_file(
            path=args.get("path", ""),
            max_chars=args.get("max_chars", 5000),
        )
    if name == "list_files":
        return list_files(path=args.get("path", ""))
    if name == "memory_store":
        return memory_store(
            key=args.get("key", ""),
            value=args.get("value", ""),
        )
    if name == "memory_search":
        return memory_search(query=args.get("query", ""))
    if name == "memory_delete":
        return memory_delete(key=args.get("key", ""))
    if name == "python_execute":
        if not python_enabled():
            return (
                "[python_execute is disabled. Set python.enabled: true in rules.yaml to allow it.]"
            )
        return python_execute(code=args.get("code", ""))
    return f"[Unknown tool: {name}]"


# ── Safe math evaluator (AST-based) ──────────────────────────────

_SAFE_NAMES = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "int": int,
    "float": float,
    "pi": math.pi,
    "e": math.e,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "ceil": math.ceil,
    "floor": math.floor,
    "pow": pow,
}

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_eval(node):
    """Recursively evaluate an AST node safely."""
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, complex)):
            return node.value
        raise ValueError(f"Unsupported constant: {node.value!r}")
    elif isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in _SAFE_OPS:
            raise ValueError(f"Unsupported operator: {op_type.__name__}")
        left = _safe_eval(node.left)
        right = _safe_eval(node.right)
        if op_type is ast.Pow and isinstance(right, (int, float)) and abs(right) > 1000:
            raise ValueError("Exponent too large")
        return _SAFE_OPS[op_type](left, right)
    elif isinstance(node, ast.UnaryOp):
        op_type = type(node.op)
        if op_type not in _SAFE_OPS:
            raise ValueError(f"Unsupported unary operator: {op_type.__name__}")
        return _SAFE_OPS[op_type](_safe_eval(node.operand))
    elif isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only simple function calls allowed")
        name = node.func.id
        if name not in _SAFE_NAMES or not callable(_SAFE_NAMES[name]):
            raise ValueError(f"Unknown function: {name}")
        args = [_safe_eval(a) for a in node.args]
        return _SAFE_NAMES[name](*args)
    elif isinstance(node, ast.Name):
        if node.id not in _SAFE_NAMES:
            raise ValueError(f"Unknown name: {node.id}")
        return _SAFE_NAMES[node.id]
    elif isinstance(node, ast.Tuple):
        return tuple(_safe_eval(e) for e in node.elts)
    else:
        raise ValueError(f"Unsupported expression: {type(node).__name__}")


# ── Auto-detect heuristics ───────────────────────────────────────

# Patterns that suggest the user wants current / factual info
_SEARCH_PATTERNS = [
    r"\btoday\b",
    r"\btonight\b",
    r"\byesterday\b",
    r"\bcurrent(ly)?\b",
    r"\blatest\b",
    r"\brecent(ly)?\b",
    r"\bright now\b",
    r"\bthis (week|month|year)\b",
    r"\bnews\b",
    r"\bheadline",
    r"\bbreaking\b",
    r"\bwho (is|was|are)\b",
    r"\bwhat (is|was|are)\b",
    r"\bwhen (is|was|did)\b",
    r"\bwhere (is|was)\b",
    r"\bhow (much|many|old)\b",
    r"\bprice\b",
    r"\bcost\b",
    r"\bstock\b",
    r"\bweather\b",
    r"\bscore\b",
    r"\bresult(s)?\b",
    r"\bstanding(s)?\b",
    r"\bupdate\b",
    r"\brelease(d)?\b",
    r"\bwhat time\b",
    r"\bwhat date\b",
    r"\bwhat day\b",
    r"\b(202[0-9])\b",  # mentions a recent year
]
_SEARCH_RE = re.compile("|".join(_SEARCH_PATTERNS), re.IGNORECASE)

# Patterns that suggest the message is a creative/coding task, NOT a search
_NOSEARCH_PATTERNS = [
    r"\bwrite (me )?(a |an )?(poem|haiku|story|song|essay|code|function|script|class)\b",
    r"\b(explain|translate|summarize|rewrite|refactor)\b",
    r"\b(implement|create|build|make|generate)\b.*\b(function|class|app|program|api)\b",
    r"```",  # code block
]
_NOSEARCH_RE = re.compile("|".join(_NOSEARCH_PATTERNS), re.IGNORECASE)


def needs_search(message: str) -> bool:
    """Heuristic: does this user message likely need a web search?"""
    if not message or len(message) < 5:
        return False
    # If it looks like a creative/coding task, skip search
    if _NOSEARCH_RE.search(message):
        return False
    # If it matches search-worthy patterns, yes
    if _SEARCH_RE.search(message):
        return True
    # Questions (ends with ?) that are longer than a few words are likely factual
    stripped = message.strip()
    return bool(stripped.endswith("?") and len(stripped.split()) >= 4)


# Math patterns
_CALC_PATTERNS = [
    r"\b\d+\s*[\+\-\*/\^%]\s*\d+",  # 5 + 3, 10 * 2
    r"\b\d+(\.\d+)?\s*%\s*(of|tip|tax)\b",  # 15% of, 15% tip
    r"\b(calculate|compute|solve|evaluate)\b",
    r"\b(square root|sqrt|log|sin|cos|tan)\b",
    r"\b(how much is|what is)\s+\d",  # "how much is 5..."
    r"\b(convert|conversion)\b.*\b(to|into)\b",
    r"\b(sum|total|average|mean)\b.*\b\d",
    r"\b\d+\s*(plus|minus|times|divided by|over)\s*\d+",
]
_CALC_RE = re.compile("|".join(_CALC_PATTERNS), re.IGNORECASE)


def needs_calculation(message: str) -> str | None:
    """If the message contains a math expression, extract it. Returns expression or None."""
    if not message:
        return None
    if not _CALC_RE.search(message):
        return None
    # Try to extract a math expression from the message
    # Look for sequences with digits and operators (must have at least one operator)
    expr_match = re.search(
        r"[\d\.\s\+\-\*/\(\)\^%]+[\+\-\*/\^%\(][\d\.\s\+\-\*/\(\)\^%]*",
        message,
    )
    if expr_match:
        expr = expr_match.group().strip().rstrip(".")
        expr = expr.replace("^", "**")
        if expr and any(c.isdigit() for c in expr) and len(expr) >= 3:
            return expr
    # Check for named math functions like sqrt(144)
    func_match = re.search(
        r"(sqrt|log|log10|log2|sin|cos|tan|ceil|floor|abs)\s*\([^)]+\)",
        message,
        re.IGNORECASE,
    )
    if func_match:
        return func_match.group()
    return None


# URL pattern
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def extract_urls(message: str) -> list[str]:
    """Extract URLs from a message."""
    if not message:
        return []
    return _URL_RE.findall(message)


# File path patterns — ~/path, /Users/path, or explicit "file:" references
_FILE_PATH_RE = re.compile(
    r"(?:~/[\w\-./]+|/Users/[\w\-./]+|/home/[\w\-./]+)",
)
_FILE_KEYWORD_RE = re.compile(
    r"\b(read|open|show|cat|view|look at|check|what.?s in|contents? of)\b",
    re.IGNORECASE,
)


def extract_file_paths(message: str) -> list[str]:
    """Extract file/directory paths from a message that the user wants to access."""
    if not message:
        return []
    paths = _FILE_PATH_RE.findall(message)
    if not paths:
        return []
    # Only return paths if the message suggests the user wants to read/view them
    if _FILE_KEYWORD_RE.search(message):
        return paths
    # If the path is very explicit (starts with ~/), include it anyway
    return [p for p in paths if p.startswith("~/")]


# ── Internal search helpers ───────────────────────────────────────


def _brave_search(query: str, num_results: int = 5) -> list[dict] | None:
    """Search via Brave Search API. Returns None if unavailable."""
    if not BRAVE_API_KEY:
        return None
    try:
        params = urllib.parse.urlencode(
            {
                "q": query,
                "count": min(num_results, 20),
            }
        )
        req = urllib.request.Request(
            f"https://api.search.brave.com/res/v1/web/search?{params}",
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "X-Subscription-Token": BRAVE_API_KEY,
            },
        )
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as resp:
            data = json.loads(resp.read())
        results = []
        for r in data.get("web", {}).get("results", [])[:num_results]:
            results.append(
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": r.get("description", ""),
                }
            )
        return results
    except (OSError, ValueError) as e:
        log.warning("Brave search failed: %s", e)
        return None


def _ddg_search(query: str, num_results: int = 5) -> list[dict] | None:
    """Search via DuckDuckGo as fallback."""
    if not _DDG_AVAILABLE:
        return None
    try:
        raw = list(_DDGS().text(query, max_results=num_results))
        results = []
        for r in raw:
            results.append(
                {
                    "title": r.get("title", ""),
                    "url": r.get("href", ""),
                    "snippet": r.get("body", ""),
                }
            )
        return results
    except Exception as e:  # noqa: BLE001 - third-party scraper raises many error types
        log.warning("DDG search failed: %s", e)
        return None
