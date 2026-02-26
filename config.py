"""hooty-ai configuration — paths, constants, defaults."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
TEMPLATES_DIR = BASE_DIR / "templates"

MODELS_YAML = DATA_DIR / "models.yaml"
RULES_YAML = DATA_DIR / "rules.yaml"

OLLAMA_BASE = os.environ.get("OLLAMA_BASE", "http://localhost:11434")

HOST = "0.0.0.0"
PORT = 7840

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

PYTHON_TIMEOUT = 10   # seconds
PYTHON_OUTPUT_CAP = 5120  # bytes

# Brave Search API key: env var → hooty-ai file → cove-chat file
BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY", "")
if not BRAVE_API_KEY:
    for _key_path in [
        DATA_DIR / "brave_api_key.txt",
        Path.home() / "cove-chat" / "brave_api_key.txt",
    ]:
        if _key_path.exists():
            BRAVE_API_KEY = _key_path.read_text().strip()
            break
