import pytest
import yaml

from hooty_ai.ollama import OllamaClient
from hooty_ai.registry import ModelRegistry

from .fake_ollama import FakeOllama


@pytest.fixture
def make_registry(tmp_path):
    def _make(fake: FakeOllama) -> ModelRegistry:
        client = OllamaClient("http://ollama.test", transport=fake.transport())
        return ModelRegistry(client, tmp_path / "models.yaml")

    return _make


def test_capabilities_and_context_come_from_ollama(make_registry):
    registry = make_registry(FakeOllama())
    registry.sync()
    qwen = registry.get("qwen3:8b")
    assert qwen["capabilities"] == ["chat", "tool_calling", "thinking"]
    assert qwen["context_length"] == 40960
    assert registry.with_capability("vision") == ["gemma3:12b"]


def test_keeps_user_notes_from_legacy_file(make_registry, tmp_path):
    legacy = {
        "models": {
            "qwen3:8b": {"notes": "daily driver", "capabilities": ["chat"], "_ollama": {"x": 1}}
        }
    }
    (tmp_path / "models.yaml").write_text(yaml.safe_dump(legacy))
    registry = make_registry(FakeOllama())
    registry.sync()
    qwen = registry.get("qwen3:8b")
    assert qwen["notes"] == "daily driver"
    assert "tool_calling" in qwen["capabilities"]  # stale hand-written list is ignored


def test_finds_models_pulled_after_sync(make_registry):
    fake = FakeOllama(models={})
    registry = make_registry(fake)
    registry.sync()
    fake.models["new:1b"] = {"capabilities": ["completion"], "ctx": 2048}
    assert registry.get("new:1b")["context_length"] == 2048


def test_update_rejects_detected_fields(make_registry):
    registry = make_registry(FakeOllama())
    registry.sync()
    with pytest.raises(ValueError):
        registry.update("qwen3:8b", {"capabilities": ["vision"]})


def test_update_persists(make_registry, tmp_path):
    registry = make_registry(FakeOllama())
    registry.sync()
    registry.update("qwen3:8b", {"notes": "fast"})
    saved = yaml.safe_load((tmp_path / "models.yaml").read_text())
    assert saved["models"]["qwen3:8b"] == {"notes": "fast"}


def test_sync_failure_keeps_previous_models(make_registry):
    fake = FakeOllama()
    registry = make_registry(fake)
    registry.sync()
    fake.down = True
    assert registry.sync() is False
    assert "qwen3:8b" in registry.all()
