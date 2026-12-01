"""Model registry: what Ollama has installed, what each model can do, and user notes.

Capabilities and context length come from Ollama's ``/api/show``, so nothing has to
be configured by hand. Only user-chosen fields (display name, notes, use cases,
default parameters) are stored in ``models.yaml``.
"""

from __future__ import annotations

import copy
import logging
import threading
from pathlib import Path

import yaml

from .ollama import OllamaClient, OllamaError

log = logging.getLogger(__name__)

# Ollama capability name -> hooty-ai capability name
_CAPABILITY_NAMES = {"completion": "chat", "tools": "tool_calling"}

EDITABLE_FIELDS = {"display_name": str, "notes": str, "use_cases": list, "parameters": dict}


class ModelRegistry:
    def __init__(self, client: OllamaClient, overrides_path: Path):
        self._client = client
        self._path = overrides_path
        self._lock = threading.Lock()
        self._models: dict[str, dict] = {}
        self._overrides = self._load_overrides()

    # ── Sync with Ollama ──────────────────────────────────────────────

    def sync(self) -> bool:
        """Refresh from Ollama. Returns False (keeping old data) if Ollama is unreachable."""
        try:
            installed = self._client.tags()
        except OllamaError as e:
            log.warning("Model sync failed: %s", e.message)
            return False
        models = {}
        for entry in installed:
            name = entry.get("name") or entry.get("model")
            if name:
                models[name] = self._build_profile(name, entry)
        with self._lock:
            self._models = models
        log.info("Model registry synced: %d models", len(models))
        return True

    def _build_profile(self, name: str, tags_entry: dict) -> dict:
        try:
            info = self._client.show(name)
        except OllamaError as e:
            log.warning("Could not inspect %s: %s", name, e.message)
            info = {}
        details = tags_entry.get("details", {})
        size = tags_entry.get("size", 0)
        profile = {
            "name": name,
            "display_name": _default_display_name(name),
            "capabilities": _capabilities(info),
            "context_length": _context_length(info),
            "memory_gb": round(size / 1024**3, 1) if size else 0,
            "family": details.get("family", ""),
            "parameter_size": details.get("parameter_size", ""),
            "quantization": details.get("quantization_level", ""),
            "use_cases": [],
            "parameters": {},
            "notes": "",
        }
        profile.update(copy.deepcopy(self._overrides.get(name, {})))
        return profile

    # ── Queries ───────────────────────────────────────────────────────

    def all(self) -> dict[str, dict]:
        with self._lock:
            return copy.deepcopy(self._models)

    def get(self, name: str) -> dict | None:
        """Look up a model, inspecting it on the spot if it was pulled after the last sync."""
        with self._lock:
            if name in self._models:
                return copy.deepcopy(self._models[name])
        try:
            installed = {m.get("name"): m for m in self._client.tags()}
        except OllamaError:
            return None
        if name not in installed:
            return None
        profile = self._build_profile(name, installed[name])
        with self._lock:
            self._models[name] = profile
        return copy.deepcopy(profile)

    def has_capability(self, name: str, capability: str) -> bool:
        profile = self.get(name)
        return bool(profile) and capability in profile["capabilities"]

    def with_capability(self, capability: str) -> list[str]:
        with self._lock:
            return [n for n, p in self._models.items() if capability in p["capabilities"]]

    # ── Changes ───────────────────────────────────────────────────────

    def update(self, name: str, changes: dict) -> dict | None:
        """Save user edits. Raises ValueError for unknown fields or wrong types."""
        for key, value in changes.items():
            if key not in EDITABLE_FIELDS:
                raise ValueError(f"'{key}' cannot be edited (it comes from Ollama)")
            if not isinstance(value, EDITABLE_FIELDS[key]):
                raise ValueError(f"'{key}' must be a {EDITABLE_FIELDS[key].__name__}")
        with self._lock:
            if name not in self._models:
                return None
            self._overrides.setdefault(name, {}).update(copy.deepcopy(changes))
            self._models[name].update(copy.deepcopy(changes))
            self._save_overrides()
            return copy.deepcopy(self._models[name])

    def delete(self, name: str) -> None:
        """Delete a model from Ollama. Raises OllamaError on failure."""
        self._client.delete(name)
        with self._lock:
            self._models.pop(name, None)

    # ── Persistence ───────────────────────────────────────────────────

    def _load_overrides(self) -> dict[str, dict]:
        if not self._path.exists():
            return {}
        data = yaml.safe_load(self._path.read_text()) or {}
        overrides = {}
        # Older files stored whole profiles; keep only the user-editable fields.
        for name, profile in (data.get("models") or {}).items():
            kept = {k: v for k, v in (profile or {}).items() if k in EDITABLE_FIELDS}
            if kept:
                overrides[name] = kept
        return overrides

    def _save_overrides(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(yaml.safe_dump({"models": self._overrides}, sort_keys=False))


def _default_display_name(name: str) -> str:
    return name.replace(":", " ").replace("-", " ").title()


def _capabilities(show_info: dict) -> list[str]:
    raw = show_info.get("capabilities") or ["completion"]
    return [_CAPABILITY_NAMES.get(c, c) for c in raw]


def _context_length(show_info: dict) -> int | None:
    for key, value in (show_info.get("model_info") or {}).items():
        if key.endswith(".context_length"):
            return int(value)
    return None
