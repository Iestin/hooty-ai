"""HTTP-level tests using Flask's test client (no real server or Ollama needed)."""

import pytest

import app as hooty_app


@pytest.fixture
def client():
    return hooty_app.app.test_client()


def test_route_endpoint(client):
    data = client.get("/api/route?message=fix this python bug").get_json()
    assert data["task_type"] == "coding"


def test_models_endpoint_hides_internal_fields(client, add_model):
    add_model("qwen3:8b", ["chat"], _ollama={"digest": "abc"})
    data = client.get("/api/models").get_json()
    assert "_ollama" not in data["qwen3:8b"]


def test_unknown_model_returns_404(client):
    assert client.get("/api/models/nope:1b").status_code == 404


def test_patch_only_updates_allowed_keys(client, add_model):
    add_model("qwen3:8b", ["chat"])
    data = client.patch("/api/models/qwen3:8b", json={"notes": "fast", "evil": 1}).get_json()
    assert data["notes"] == "fast"
    assert "evil" not in data
