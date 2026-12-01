"""Persistent memory: small key/value facts the model can save and recall."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

from .base import ToolContext, tool

log = logging.getLogger(__name__)


class MemoryStore:
    """Memories saved as a JSON list in one file. Thread-safe."""

    def __init__(self, path: Path, max_entries: int = 100):
        self.path = path
        self.max_entries = max_entries
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            return json.loads(self.path.read_text()) or []
        except (OSError, ValueError) as e:
            log.warning("Could not read %s: %s", self.path, e)
            return []

    def store(self, key: str, value: str) -> str:
        key, value = key.strip(), value.strip()
        if not key or not value:
            return "[Error: memory key and value cannot be empty]"
        with self._lock:
            memories = self.all()
            timestamp = datetime.now().astimezone().isoformat()
            for memory in memories:
                if memory["key"].lower() == key.lower():
                    old = memory["value"]
                    memory.update(value=value, updated_at=timestamp)
                    self._save(memories)
                    return f"Updated memory '{key}' (was: {old})"
            if len(memories) >= self.max_entries:
                return f"[Memory full ({self.max_entries} entries). Delete some first.]"
            memories.append(
                {"key": key, "value": value, "created_at": timestamp, "updated_at": timestamp}
            )
            self._save(memories)
        return f"Remembered '{key}': {value}"

    def search(self, query: str) -> list[dict]:
        words = re.findall(r"[a-z0-9]+", query.lower())
        memories = self.all()
        if not words:
            return memories
        return [m for m in memories if any(w in f"{m['key']} {m['value']}".lower() for w in words)]

    def delete(self, key: str) -> dict | None:
        with self._lock:
            memories = self.all()
            for i, memory in enumerate(memories):
                if memory["key"].lower() == key.strip().lower():
                    removed = memories.pop(i)
                    self._save(memories)
                    return removed
        return None

    def _save(self, memories: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(memories, indent=2))


def format_memories(memories: list[dict]) -> str:
    return "\n".join(f"- {m['key']}: {m['value']}" for m in memories)


@tool(
    "Save something to persistent memory so you can recall it later. Use when the user "
    "tells you to remember a preference, fact, or detail. An existing key is updated.",
    params={
        "key": {
            "type": "string",
            "description": "Short label (e.g. 'preferred_units', 'dog_name', 'work_schedule')",
        },
        "value": {
            "type": "string",
            "description": "The fact as a full sentence, e.g. 'My favourite colour is teal'",
        },
    },
    required=("key", "value"),
)
def memory_store(ctx: ToolContext, key: str, value: str) -> str:
    return ctx.memory.store(key, value)


@tool(
    "Search your persistent memory for stored information about the user.",
    params={"query": {"type": "string", "description": "Words to look for in keys and values"}},
    required=("query",),
)
def memory_search(ctx: ToolContext, query: str) -> str:
    matches = ctx.memory.search(query)
    if not matches:
        return f"[No memories matching '{query}'.]"
    return f"Stored memories ({len(matches)}):\n{format_memories(matches)}"


@tool(
    "Delete a memory by its key. Use when the user asks you to forget something.",
    params={"key": {"type": "string", "description": "The key of the memory to delete"}},
    required=("key",),
)
def memory_delete(ctx: ToolContext, key: str) -> str:
    removed = ctx.memory.delete(key)
    if removed is None:
        return f"[No memory found with key '{key}'.]"
    return f"Forgot '{removed['key']}': {removed['value']}"
