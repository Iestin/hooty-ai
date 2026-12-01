"""Opt-in Python execution in a restricted subprocess.

This is NOT a security sandbox: the import blocklist can be bypassed. It only guards
against accidents. It is off unless ``python.enabled: true`` is set in hooty.yaml.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from contextlib import suppress

from .base import ToolContext, tool

BLOCKED_MODULES = {
    "os", "subprocess", "shutil", "pathlib", "glob", "socket", "http", "urllib",
    "requests", "httpx", "ftplib", "smtplib", "telnetlib", "ctypes", "importlib",
    "runpy", "signal", "multiprocessing", "threading", "webbrowser",
}  # fmt: skip

_PRELUDE = """
import builtins as _b
def _guarded_import(name, *args, _blocked={blocked!r}, _real=_b.__import__, **kwargs):
    if name.split(".")[0] in _blocked:
        raise ImportError(f"Module '{{name}}' is not available here")
    return _real(name, *args, **kwargs)
_b.__import__ = _guarded_import
del _b, _guarded_import
"""


def _limit_resources(cpu_seconds: int) -> None:
    import resource  # Unix only; this runs in the child process before Python starts

    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
    with suppress(ValueError, AttributeError):  # not on every platform
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))


@tool(
    "Execute Python code in a restricted subprocess with a short timeout. Use for "
    "calculations, data processing, or when the user asks to run code. The standard "
    "library is available. Output is captured from stdout/stderr.",
    params={"code": {"type": "string", "description": "The Python code to execute"}},
    required=("code",),
    enabled_if=lambda ctx: bool(ctx.settings.get("python", "enabled")),
)
def python_execute(ctx: ToolContext, code: str) -> str:
    if not code.strip():
        return "Error: empty code"
    timeout = int(ctx.settings.get("python", "timeout"))
    cap = int(ctx.settings.get("python", "output_cap"))
    workdir = tempfile.gettempdir()

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(_PRELUDE.format(blocked=BLOCKED_MODULES) + code)
        script = f.name
    try:
        result = subprocess.run(
            [sys.executable, script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={"PATH": "/usr/bin:/bin", "HOME": workdir, "PYTHONDONTWRITEBYTECODE": "1"},
            cwd=workdir,
            preexec_fn=(lambda: _limit_resources(timeout)) if os.name == "posix" else None,
        )
    except subprocess.TimeoutExpired:
        return f"Error: code timed out after {timeout} seconds"
    except OSError as e:
        return f"Error executing code: {e}"
    finally:
        with suppress(OSError):
            os.unlink(script)

    parts = []
    if result.stdout:
        parts.append(f"Output:\n{result.stdout[:cap]}")
    if result.stderr:
        parts.append(f"Errors:\n{result.stderr[:cap]}")
    if result.returncode != 0:
        parts.append(f"Exit code: {result.returncode}")
    return "\n".join(parts) or "(no output)"
