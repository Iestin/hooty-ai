"""hooty-ai configuration — paths, constants, defaults."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("HOOTY_DATA_DIR", BASE_DIR / "data"))
TEMPLATES_DIR = BASE_DIR / "templates"

MODELS_YAML = DATA_DIR / "models.yaml"
RULES_YAML = DATA_DIR / "rules.yaml"

OLLAMA_BASE = os.environ.get("OLLAMA_BASE", "http://localhost:11434")

# Reachable from the whole LAN by default; the API has no auth, so set
# HOOTY_HOST=127.0.0.1 on untrusted networks.
HOST = os.environ.get("HOOTY_HOST", "0.0.0.0")
PORT = int(os.environ.get("HOOTY_PORT", "7840"))

# How long to wait for Ollama responses (seconds)
OLLAMA_TIMEOUT = 300

# Default capabilities assigned to unknown models
DEFAULT_CAPABILITIES = ["chat"]
DEFAULT_CONTEXT_LENGTH = 8192

# ── Search / Tool config ──────────────────────────────────────────
MAX_TOOL_ROUNDS = 5
SEARCH_TIMEOUT = 10

MEMORY_FILE = DATA_DIR / "memory.json"
MAX_MEMORIES = 100

PYTHON_TIMEOUT = 10  # seconds
PYTHON_OUTPUT_CAP = 5120  # bytes

# Brave Search API key: env var, then data/brave_api_key.txt
BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY", "")
if not BRAVE_API_KEY:
    _key_path = DATA_DIR / "brave_api_key.txt"
    if _key_path.exists():
        BRAVE_API_KEY = _key_path.read_text().strip()
