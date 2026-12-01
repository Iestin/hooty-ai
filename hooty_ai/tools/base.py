"""Tool plumbing: the @tool decorator, the registry it fills, and the ToolBox that runs tools."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..knowledge import KnowledgeBase
    from ..settings import Settings
    from .memory import MemoryStore

log = logging.getLogger(__name__)


@dataclass
class ToolContext:
    """What a tool may use: settings, the memory store, and the knowledge base."""

    settings: Settings
    memory: MemoryStore
    knowledge: KnowledgeBase


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    func: Callable[..., str]
    params: dict[str, dict] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    enabled_if: Callable[[ToolContext], bool] = lambda ctx: True

    def definition(self) -> dict:
        """The tool in Ollama's function-calling format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.params,
                    "required": list(self.required),
                },
            },
        }


REGISTRY: dict[str, Tool] = {}


def tool(
    description: str,
    params: dict[str, dict] | None = None,
    required: tuple[str, ...] = (),
    enabled_if: Callable[[ToolContext], bool] | None = None,
    registry: dict[str, Tool] | None = None,
):
    """Register a function as a tool. Its first argument is the ToolContext.

    Tools go in the global REGISTRY (offered everywhere) unless another `registry` is given,
    e.g. Code's project tools, which are only offered in project chats.
    """
    target = REGISTRY if registry is None else registry

    def decorator(func: Callable[..., str]) -> Callable[..., str]:
        target[func.__name__] = Tool(
            name=func.__name__,
            description=description,
            func=func,
            params=params or {},
            required=required,
            enabled_if=enabled_if or (lambda ctx: True),
        )
        return func

    return decorator


def _to_bool(value: Any) -> bool:
    """Models send booleans as true, "true", 1, or "yes"."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


_CASTS = {"integer": int, "number": float, "string": str, "boolean": _to_bool}


class ToolBox:
    """The tools available right now, given the current settings."""

    def __init__(self, ctx: ToolContext, tools: dict[str, Tool] | None = None):
        self.ctx = ctx
        self._tools = REGISTRY if tools is None else tools

    def enabled(self) -> list[Tool]:
        return [t for t in self._tools.values() if t.enabled_if(self.ctx)]

    def definitions(self) -> list[dict]:
        return [t.definition() for t in self.enabled()]

    def run(self, name: str, args: Any) -> str:
        """Run a tool call from a model. Always returns text the model can read."""
        tools = {t.name: t for t in self.enabled()}
        if name not in tools:
            return (
                f"Error: tool '{name}' does not exist. Available tools: {', '.join(sorted(tools))}"
            )
        selected = tools[name]
        if isinstance(args, str):  # some models send arguments as a JSON string
            try:
                args = json.loads(args or "{}")
            except ValueError:
                return f"Error: arguments for {name} are not valid JSON"
        if not isinstance(args, dict):
            return f"Error: arguments for {name} must be an object"

        accepted = set(inspect.signature(selected.func).parameters) - {"ctx"}
        kwargs = {}
        for key, value in args.items():
            if key not in accepted:
                continue
            cast = _CASTS.get(selected.params.get(key, {}).get("type", ""))
            try:
                kwargs[key] = cast(value) if cast and value is not None else value
            except (TypeError, ValueError):
                return f"Error: argument '{key}' for {name} has the wrong type"
        missing = [r for r in selected.required if r not in kwargs]
        if missing:
            return f"Error: {name} is missing required argument(s): {', '.join(missing)}"

        log.info("Running tool %s(%s)", name, json.dumps(kwargs)[:200])
        return selected.func(self.ctx, **kwargs)
