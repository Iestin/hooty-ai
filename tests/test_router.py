import pytest

from hooty_ai.router import detect_task_type


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("fix this python bug", "coding"),
        ("I get a traceback when I run it", "coding"),
        ("explain why the sky is blue", "reasoning"),
        ("what do you see in this screenshot", "vision"),
        ("hi, how are you?", "chat"),
    ],
)
def test_detect_task_type(message, expected):
    assert detect_task_type(message) == expected


def test_route_endpoint_uses_routing_table(client):
    data = client.get("/api/route?message=debug this script").get_json()
    assert data == {"model": "qwen2.5-coder:14b", "task_type": "coding", "auto_detected": True}


def test_route_falls_back_to_default_when_model_missing(client, settings):
    settings.update_from_api({"routing": {"default": "qwen3:8b", "reasoning": "missing:1b"}})
    assert client.get("/api/route?task=reasoning").get_json()["model"] == "qwen3:8b"


def test_images_route_to_an_installed_vision_model(client):
    # The default table says qwen2.5vl:7b, which isn't installed; gemma3 has vision.
    data = client.get("/api/route?message=hi&images=true").get_json()
    assert data["model"] == "gemma3:12b"
