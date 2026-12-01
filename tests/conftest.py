"""Shared fixtures: every test gets its own data dir, settings, and fake Ollama."""

from __future__ import annotations

from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from hooty_ai.app import create_app
from hooty_ai.knowledge import KnowledgeBase
from hooty_ai.ollama import OllamaClient
from hooty_ai.settings import Settings
from hooty_ai.tools import MemoryStore, ToolBox, ToolContext

from .fake_ollama import FakeOllama

PASSWORD = "correct horse battery"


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
    settings = Settings.load(data, env={})
    # A fast hash keeps tests quick; real passwords use werkzeug's slow default.
    settings.set_password_hash(generate_password_hash(PASSWORD, method="pbkdf2:sha256:1"))
    return settings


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
    """A browser that has already signed in."""
    test_client = app.test_client()
    test_client.post("/login", data={"password": PASSWORD})
    return test_client


@pytest.fixture
def anonymous(app):
    """A browser that hasn't signed in."""
    return app.test_client()


@pytest.fixture
def toolbox(settings, tmp_path) -> ToolBox:
    context = ToolContext(
        settings, MemoryStore(tmp_path / "memory.json"), KnowledgeBase(tmp_path / "knowledge.db")
    )
    return ToolBox(context)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A fake home folder, so Code's credentials and projects (~/projects) are temporary."""
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path
