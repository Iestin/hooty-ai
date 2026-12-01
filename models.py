"""Model registry — load/save profiles, sync with Ollama, capability queries."""

from __future__ import annotations

import json
import logging
import urllib.request

import yaml

from config import DEFAULT_CAPABILITIES, DEFAULT_CONTEXT_LENGTH, MODELS_YAML, OLLAMA_BASE

log = logging.getLogger(__name__)

# ── In-memory registry ──────────────────────────────────────────────

_models: dict[str, dict] = {}


def _default_profile(name: str) -> dict:
    """Generate a bare-bones profile for an unknown model."""
    display = name.replace(":", " ").replace("-", " ").title()
    return {
        "display_name": display,
        "capabilities": list(DEFAULT_CAPABILITIES),
        "context_length": DEFAULT_CONTEXT_LENGTH,
        "memory_gb": 0,
        "use_cases": ["general"],
        "parameters": {},
        "notes": "",
    }


# ── YAML persistence ────────────────────────────────────────────────


def load_profiles() -> dict[str, dict]:
    """Load model profiles from models.yaml."""
    if not MODELS_YAML.exists():
        return {}
    try:
        data = yaml.safe_load(MODELS_YAML.read_text()) or {}
        return data.get("models", {})
    except (yaml.YAMLError, OSError) as e:
        log.warning("Failed to load models.yaml: %s", e)
        return {}


def save_profiles(profiles: dict[str, dict]) -> None:
    """Write model profiles back to models.yaml."""
    MODELS_YAML.parent.mkdir(parents=True, exist_ok=True)
    data = {"models": profiles}
    MODELS_YAML.write_text(yaml.dump(data, default_flow_style=False, sort_keys=False))


# ── Ollama sync ─────────────────────────────────────────────────────


def fetch_ollama_models() -> list[dict]:
    """Fetch installed models from Ollama's /api/tags."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        return data.get("models", [])
    except (OSError, ValueError) as e:  # URLError is an OSError; bad JSON is a ValueError
        log.warning("Cannot reach Ollama: %s", e)
        return []


def fetch_running_models() -> list[dict]:
    """Fetch currently loaded models from Ollama's /api/ps."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE}/api/ps", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        return data.get("models", [])
    except (OSError, ValueError) as e:
        log.warning("Cannot fetch running models: %s", e)
        return []


def sync_with_ollama() -> dict[str, dict]:
    """
    Merge Ollama's installed models with saved profiles.
    - New models get a default profile.
    - Removed models get flagged with _removed: true.
    - Existing profiles are preserved.
    """
    global _models
    profiles = load_profiles()
    ollama_models = fetch_ollama_models()
    ollama_names = set()

    for m in ollama_models:
        name = m.get("name", "")
        if not name:
            continue
        ollama_names.add(name)

        if name not in profiles:
            profiles[name] = _default_profile(name)
            log.info("New model discovered: %s", name)

        # Merge Ollama metadata we can detect
        profiles[name].pop("_removed", None)
        size_bytes = m.get("size", 0)
        if size_bytes and not profiles[name].get("memory_gb"):
            profiles[name]["memory_gb"] = round(size_bytes / (1024**3), 1)

        # Store raw Ollama metadata for reference
        profiles[name]["_ollama"] = {
            "size": m.get("size", 0),
            "modified_at": m.get("modified_at", ""),
            "digest": m.get("digest", ""),
            "family": m.get("details", {}).get("family", ""),
            "parameter_size": m.get("details", {}).get("parameter_size", ""),
            "quantization": m.get("details", {}).get("quantization_level", ""),
        }

    # Flag models no longer in Ollama
    for name in list(profiles.keys()):
        if name not in ollama_names:
            profiles[name]["_removed"] = True

    save_profiles(profiles)
    _models = profiles
    return profiles


def init():
    """Initialize the model registry on startup."""
    global _models
    _models = sync_with_ollama()
    active = {k: v for k, v in _models.items() if not v.get("_removed")}
    log.info("Model registry loaded: %d models (%d active)", len(_models), len(active))


# ── Query API ───────────────────────────────────────────────────────


def get_all() -> dict[str, dict]:
    """Return all active model profiles (excludes removed)."""
    return {k: v for k, v in _models.items() if not v.get("_removed")}


def get(name: str) -> dict | None:
    """Get a single model profile by name."""
    return _models.get(name)


def update(name: str, updates: dict) -> dict | None:
    """Update a model profile. Returns the updated profile or None."""
    if name not in _models:
        return None

    allowed_keys = {
        "display_name",
        "capabilities",
        "context_length",
        "memory_gb",
        "use_cases",
        "parameters",
        "notes",
    }
    for key, value in updates.items():
        if key in allowed_keys:
            _models[name][key] = value

    save_profiles(_models)
    return _models[name]


def delete(name: str) -> bool:
    """Delete a model from Ollama."""
    try:
        req_data = json.dumps({"name": name}).encode()
        req = urllib.request.Request(
            f"{OLLAMA_BASE}/api/delete",
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="DELETE",
        )
        with urllib.request.urlopen(req, timeout=30):
            pass
        # Remove from registry
        _models.pop(name, None)
        save_profiles(_models)
        return True
    except (OSError, ValueError) as e:
        log.error("Failed to delete model %s: %s", name, e)
        return False


def get_by_capability(capability: str) -> list[str]:
    """Return model names that have a given capability."""
    return [
        name
        for name, profile in _models.items()
        if not profile.get("_removed") and capability in profile.get("capabilities", [])
    ]


def get_by_use_case(use_case: str) -> list[str]:
    """Return model names tagged for a given use case."""
    return [
        name
        for name, profile in _models.items()
        if not profile.get("_removed") and use_case in profile.get("use_cases", [])
    ]


def get_parameters(name: str) -> dict:
    """Get model-specific parameter defaults."""
    profile = _models.get(name, {})
    return profile.get("parameters", {})


def has_capability(name: str, capability: str) -> bool:
    """Check if a model has a specific capability."""
    profile = _models.get(name, {})
    return capability in profile.get("capabilities", [])
