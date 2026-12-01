"""Read-only access to local files inside the configured allowed directories."""

from __future__ import annotations

from pathlib import Path

from .base import ToolContext, tool

BINARY_EXTENSIONS = {
    ".exe", ".bin", ".dll", ".so", ".dylib", ".o", ".a",
    ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".rar",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".mp3", ".mp4", ".avi", ".mov", ".mkv", ".wav", ".flac",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".db", ".sqlite", ".sqlite3", ".pyc", ".class", ".wasm",
}  # fmt: skip
MAX_LISTED = 100


def resolve_allowed(ctx: ToolContext, path_str: str) -> tuple[Path | None, str | None]:
    """Resolve a path (following symlinks and ..) and check it is inside an allowed dir.

    Returns (path, None) if allowed, or (None, error message) if not.
    """
    if not path_str:
        return None, "No path provided"
    allowed = [Path(p).expanduser().resolve() for p in ctx.settings.get("files", "allowed_paths")]
    allowed = [p for p in allowed if p.exists()]
    if not allowed:
        return None, "No allowed directories are configured (files.allowed_paths in hooty.yaml)"
    resolved = Path(path_str).expanduser().resolve()
    if any(resolved.is_relative_to(root) for root in allowed):
        return resolved, None
    roots = ", ".join(str(p) for p in allowed)
    return None, f"Path '{path_str}' is outside allowed directories: {roots}"


@tool(
    "Read the contents of a local file. Only files within allowed directories can be read. "
    "Use when the user asks about a file on their machine.",
    params={
        "path": {"type": "string", "description": "Path to the file (absolute or ~/relative)"},
        "max_chars": {"type": "integer", "description": "Max characters to return (default 5000)"},
    },
    required=("path",),
)
def read_file(ctx: ToolContext, path: str, max_chars: int = 5000) -> str:
    max_chars = max(500, min(max_chars or 5000, 50000))
    resolved, error = resolve_allowed(ctx, path)
    if error:
        return f"[{error}]"
    if not resolved.is_file():
        return f"[Not a file: {path}]" if resolved.exists() else f"[File not found: {path}]"
    if resolved.suffix.lower() in BINARY_EXTENSIONS:
        size = _format_size(resolved.stat().st_size)
        return f"[Binary file: {resolved.name} ({size}) — cannot display contents]"
    try:
        text = resolved.read_text(errors="replace")
    except OSError as e:
        return f"[Error reading {path}: {e}]"
    if len(text) > max_chars:
        return (
            f"Contents of {resolved.name} (first {max_chars} chars of {len(text)}):"
            f"\n\n{text[:max_chars]}\n\n[...truncated]"
        )
    return f"Contents of {resolved.name}:\n\n{text}"


@tool(
    "List files and directories at a given path. Only allowed directories can be listed. "
    "Shows name, type, and size.",
    params={"path": {"type": "string", "description": "Directory path (absolute or ~/relative)"}},
    required=("path",),
)
def list_files(ctx: ToolContext, path: str) -> str:
    resolved, error = resolve_allowed(ctx, path)
    if error:
        return f"[{error}]"
    if not resolved.is_dir():
        return f"[Not a directory: {path}]" if resolved.exists() else f"[Not found: {path}]"
    try:
        entries = sorted(resolved.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError as e:
        return f"[Cannot list {path}: {e}]"
    if not entries:
        return f"Directory {resolved.name}/ is empty."
    lines = [f"Contents of {resolved}/ ({len(entries)} items):\n"]
    for entry in entries[:MAX_LISTED]:
        try:
            suffix = "/" if entry.is_dir() else f"  ({_format_size(entry.stat().st_size)})"
        except OSError:
            suffix = "  [access denied]"
        lines.append(f"  {entry.name}{suffix}")
    if len(entries) > MAX_LISTED:
        lines.append(f"\n  ... and {len(entries) - MAX_LISTED} more items")
    return "\n".join(lines)


def _format_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"
