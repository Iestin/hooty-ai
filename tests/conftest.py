"""Shared fixtures: every test gets its own data dir, settings, and fake Ollama."""

from __future__ import annotations

from pathlib import Path

import pytest

from hooty_ai.app import create_app
from hooty_ai.knowledge import KnowledgeBase
from hooty_ai.ollama import OllamaClient
from hooty_ai.settings import Settings
from hooty_ai.tools import MemoryStore, ToolBox, ToolContext

from .fake_ollama import FakeOllama


@pytest.fixture
def allowed_dir(tmp_path) -> Path:
    path = tmp_path / "allowed"
    path.mkdir()
    return path


@pytest.fixture
def settings(tmp_path, allowed_dir) -> Settings:
    data = tmp_path / "data"
    data.mkdir()
    (data / "hooty.yaml").write_text(
        f"files:\n  allowed_paths: ['{allowed_dir}']\nsearch:\n  auto_search: false\n"
    )
    return Settings.load(data, env={})


@pytest.fixture
def ollama() -> FakeOllama:
    return FakeOllama()


@pytest.fixture
def app(settings, ollama):
    client = OllamaClient("http://ollama.test", transport=ollama.transport())
    app = create_app(settings, client)
    app.extensions["hooty"].registry.sync()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def toolbox(settings, tmp_path) -> ToolBox:
    context = ToolContext(
        settings, MemoryStore(tmp_path / "memory.json"), KnowledgeBase(tmp_path / "knowledge.db")
    )
    return ToolBox(context)
