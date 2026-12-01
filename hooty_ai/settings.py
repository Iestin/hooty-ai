"""Settings: one YAML file (``<data dir>/hooty.yaml``) layered over defaults and env vars.

Precedence, lowest to highest: built-in defaults < hooty.yaml < environment variables.
Only the values from hooty.yaml are written back when settings change, so secrets
passed through the environment are never saved to disk.
"""

from __future__ import annotations

import copy
import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

CONFIG_FILENAME = "hooty.yaml"


class _ReadableDumper(yaml.SafeDumper):
    """Writes multi-line strings (like the system prompt) as readable | blocks."""


_ReadableDumper.add_representer(
    str,
    lambda dumper, value: dumper.represent_scalar(
        "tag:yaml.org,2002:str", value, style="|" if "\n" in value else None
    ),
)


def dump_yaml(data: dict) -> str:
    return yaml.dump(data, Dumper=_ReadableDumper, sort_keys=False, allow_unicode=True)


DEFAULTS: dict[str, Any] = {
    "server": {"host": "0.0.0.0", "port": 7840},
    "ollama": {"url": "http://localhost:11434", "timeout": 300},
    "user": {"name": "", "timezone": ""},
    "system_instructions": (
        "You are a helpful AI assistant running locally.\n"
        "Be concise and direct. Cite sources when using search results.\n"
        "Today is {date} ({day_of_week}).\n"
    ),
    "routing": {
        "default": "qwen3:8b",
        "coding": "qwen2.5-coder:14b",
        "vision": "qwen2.5vl:7b",
        "reasoning": "cogito:8b",
    },
    "tools": {"enabled": True, "max_rounds": 5},
    "search": {"enabled": True, "auto_search": True, "brave_api_key": ""},
    "files": {"allowed_paths": ["~/Documents", "~/Desktop", "~/Downloads"]},
    "python": {"enabled": False, "timeout": 10, "output_cap": 5120},
    "memory": {"max_entries": 100},
    # Context window assumed when budgeting injected text, unless a model sets num_ctx.
    "context": {"default_num_ctx": 8192},
    # Web UI login. The hash is set with `hooty-ai password`, never through the API.
    "auth": {"password_hash": "", "session_days": 30},
    # Code: projects live in <projects_dir>/<account>/<project>. Not editable over the API.
    "code": {"projects_dir": "~/projects"},
}

# env var -> (section, key, type)
ENV_OVERRIDES: dict[str, tuple[str, str, type]] = {
    "HOOTY_HOST": ("server", "host", str),
    "HOOTY_PORT": ("server", "port", int),
    "OLLAMA_BASE": ("ollama", "url", str),
    "BRAVE_API_KEY": ("search", "brave_api_key", str),
}

# Sections the dashboard API may change. File access and Python execution are
# deliberately excluded: the API has no auth, so widening those must be done in the file.
API_EDITABLE = {
    "user": {"name": str, "timezone": str},
    "system_instructions": str,
    "routing": dict,
    "search": {"enabled": bool, "auto_search": bool},
}


def _deep_merge(base: dict, override: Mapping) -> dict:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


class SettingsError(ValueError):
    """Raised when an API settings update has the wrong shape."""


class Settings:
    """All hooty-ai configuration, loaded once and shared by every component."""

    def __init__(self, data_dir: Path, file_values: dict, env: Mapping[str, str]):
        self.data_dir = data_dir
        self._file_values = file_values
        self._env = dict(env)
        self._lock = threading.Lock()
        self._values = self._resolve()
        self._mtime = self._file_mtime()

    # ── Loading ───────────────────────────────────────────────────────

    @classmethod
    def load(cls, data_dir: Path | str | None = None, env: Mapping[str, str] | None = None):
        """Load settings from ``data_dir`` (default: $HOOTY_DATA_DIR or ./data)."""
        env = os.environ if env is None else env
        data_dir = Path(data_dir or env.get("HOOTY_DATA_DIR") or "data").expanduser()
        data_dir.mkdir(parents=True, exist_ok=True)

        path = data_dir / CONFIG_FILENAME
        if path.exists():
            file_values = yaml.safe_load(path.read_text()) or {}
        else:
            file_values = _migrate_legacy_files(data_dir)
            if file_values:
                path.write_text(dump_yaml(file_values))
                log.info("Migrated legacy settings into %s", path)
        if not isinstance(file_values, dict):
            raise SettingsError(f"{path} must contain a YAML mapping")
        return cls(data_dir, file_values, env)

    def _resolve(self) -> dict:
        values = _deep_merge(DEFAULTS, self._file_values)
        if "routing" in self._file_values:  # a saved table replaces the default one
            values["routing"] = copy.deepcopy(self._file_values["routing"])
        for var, (section, key, cast) in ENV_OVERRIDES.items():
            if self._env.get(var):
                values[section][key] = cast(self._env[var])
        if not values["search"]["brave_api_key"]:
            legacy_key = self.data_dir / "brave_api_key.txt"
            if legacy_key.exists():
                values["search"]["brave_api_key"] = legacy_key.read_text().strip()
        return values

    # ── Reading ───────────────────────────────────────────────────────

    def get(self, section: str, key: str | None = None) -> Any:
        value = self._values[section]
        return value if key is None else value[key]

    def api_view(self) -> dict:
        """The settings the dashboard can see and edit."""
        return {name: copy.deepcopy(self._values[name]) for name in API_EDITABLE}

    # ── Writing ───────────────────────────────────────────────────────

    def update_from_api(self, changes: Mapping) -> None:
        """Apply a dashboard edit. Unknown keys or wrong types raise SettingsError."""
        clean = _validate(changes, API_EDITABLE, path="")
        with self._lock:
            # Routing is replaced wholesale so the dashboard can remove task types.
            if "routing" in clean:
                self._file_values.pop("routing", None)
            self._file_values = _deep_merge(self._file_values, clean)
            self._values = self._resolve()
            self._save()

    def _file_mtime(self) -> tuple[int, int]:
        """(modified time in ns, size): changes whenever the file is rewritten."""
        path = self.data_dir / CONFIG_FILENAME
        if not path.exists():
            return (0, 0)
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size)

    def reload_if_changed(self) -> None:
        """Pick up edits made to hooty.yaml outside this process (e.g. a new password)."""
        mtime = self._file_mtime()
        if mtime == self._mtime:
            return
        with self._lock:
            path = self.data_dir / CONFIG_FILENAME
            try:
                values = yaml.safe_load(path.read_text()) or {} if path.exists() else {}
            except (OSError, yaml.YAMLError) as e:
                log.warning("Ignoring unreadable %s: %s", path, e)
                return
            if isinstance(values, dict):
                self._file_values = values
                self._values = self._resolve()
            self._mtime = mtime

    def set_password_hash(self, password_hash: str) -> None:
        """Store a new web UI password hash (used by the `hooty-ai password` command)."""
        with self._lock:
            self._file_values = _deep_merge(
                self._file_values, {"auth": {"password_hash": password_hash}}
            )
            self._values = self._resolve()
            self._save()

    def _save(self) -> None:
        path = self.data_dir / CONFIG_FILENAME
        path.write_text(dump_yaml(self._file_values))
        self._mtime = self._file_mtime()


def _validate(changes: Any, schema: Any, path: str) -> Any:
    if isinstance(schema, dict):
        if not isinstance(changes, Mapping):
            raise SettingsError(f"{path or 'settings'} must be an object")
        unknown = set(changes) - set(schema)
        if unknown:
            raise SettingsError(f"Cannot change {', '.join(sorted(unknown))} via the API")
        return {k: _validate(v, schema[k], f"{path}.{k}".strip(".")) for k, v in changes.items()}
    if schema is dict:
        if not isinstance(changes, Mapping) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in changes.items()
        ):
            raise SettingsError(f"{path} must map names to strings")
        return dict(changes)
    if not isinstance(changes, schema):
        raise SettingsError(f"{path} must be a {schema.__name__}")
    return changes


def _migrate_legacy_files(data_dir: Path) -> dict:
    """Build hooty.yaml values from the old rules.yaml, if there is one."""
    rules_path = data_dir / "rules.yaml"
    if not rules_path.exists():
        return {}
    old = yaml.safe_load(rules_path.read_text()) or {}
    migrated = {k: old[k] for k in ("user", "system_instructions", "routing", "files") if k in old}
    if "search" in old:
        # The old search.enabled switched off every tool, not just search.
        migrated["tools"] = {"enabled": bool(old["search"].get("enabled", True))}
        migrated["search"] = {"auto_search": bool(old["search"].get("auto_search", True))}
    if "python" in old:
        migrated["python"] = old["python"]
    return migrated
