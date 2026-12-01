"""Sandboxed Python code execution tool."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import os

from config import PYTHON_TIMEOUT, PYTHON_OUTPUT_CAP

PYTHON_EXEC_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "python_execute",
        "description": "Execute Python code in a sandboxed subprocess with a 10-second timeout. Use for data processing, calculations, demonstrations, or when the user asks to write and run code. Standard library is available. Output is captured from stdout/stderr.",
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
}


def python_execute(code: str) -> str:
    """Execute Python code in a sandboxed subprocess."""
    if not code.strip():
        return "Error: empty code"

    # Write code to temp file
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(code)
        tmp_path = f.name

    try:
        # Run in subprocess with restricted env
        env = {
            "PATH": "/usr/bin:/usr/local/bin",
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
    except Exception as e:
        return f"Error executing code: {e}"
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
