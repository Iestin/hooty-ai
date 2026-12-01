"""Tool registry and dispatcher for Cove Chat."""
from __future__ import annotations

import json
from typing import Any

from tools.datetime_tool import get_current_datetime, DATETIME_TOOL_DEF
from tools.calculator import calculate, CALCULATOR_TOOL_DEF
from tools.web_search import web_search, WEB_SEARCH_TOOL_DEF
from tools.python_exec import python_execute, PYTHON_EXEC_TOOL_DEF

# Registry: name -> (function, ollama tool definition)
TOOL_REGISTRY: dict[str, tuple[Any, dict]] = {
    "get_current_datetime": (get_current_datetime, DATETIME_TOOL_DEF),
    "web_search":           (web_search, WEB_SEARCH_TOOL_DEF),
    "calculate":            (calculate, CALCULATOR_TOOL_DEF),
    "python_execute":       (python_execute, PYTHON_EXEC_TOOL_DEF),
}


def get_tool_definitions() -> list[dict]:
    """Return list of tool definitions in Ollama/OpenAI format."""
    return [defn for _, defn in TOOL_REGISTRY.values()]


def execute_tool(name: str, arguments: dict) -> str:
    """Execute a tool by name with given arguments. Returns result as string."""
    if name not in TOOL_REGISTRY:
        return json.dumps({"error": f"Unknown tool: {name}"})
    func, _ = TOOL_REGISTRY[name]
    try:
        result = func(**arguments)
        if isinstance(result, str):
            return result
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": f"Tool '{name}' failed: {str(e)}"})


def register_tool(name: str, func: Any, definition: dict) -> None:
    """Register an additional tool (used by knowledge base, etc.)."""
    TOOL_REGISTRY[name] = (func, definition)
