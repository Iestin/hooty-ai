"""Shared fixtures. Points hooty-ai at a temp data dir so tests never touch real data."""

from __future__ import annotations

import os
import tempfile

# Must run before any hooty-ai module imports config.
os.environ["HOOTY_DATA_DIR"] = tempfile.mkdtemp(prefix="hooty-test-")

import pytest

import models
import rules
import tools


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    """Give every test default rules, an empty model registry, and its own memory file."""
    rules._rules = rules._defaults()
    rules._rules["search"] = {"enabled": True, "auto_search": False}
    models._models = {}
    monkeypatch.setattr(tools, "MEMORY_FILE", tmp_path / "memory.json")
    yield


@pytest.fixture
def add_model():
    """Register a fake model profile, as if Ollama reported it."""

    def _add(name: str, capabilities: list[str], **extra) -> None:
        models._models[name] = {"capabilities": capabilities, "parameters": {}, **extra}

    return _add
