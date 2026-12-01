import pytest

import router


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("fix this python bug", "coding"),
        ("refactor this function", "coding"),
        ("I get a traceback when I run it", "coding"),
        ("explain why the sky is blue, step by step", "reasoning"),
        ("what do you see in this screenshot", "vision"),
        ("hi, how are you?", "chat"),
    ],
)
def test_detect_task_type(message, expected):
    assert router.detect_task_type(message) == expected


def test_images_always_route_to_vision():
    assert router.detect_task_type("write a function", has_images=True) == "vision"


def test_route_uses_routing_table(add_model):
    add_model("qwen2.5-coder:14b", ["chat"])
    result = router.route(message="debug this script")
    assert result == {"model": "qwen2.5-coder:14b", "task_type": "coding", "auto_detected": True}


def test_route_falls_back_to_default_when_model_missing():
    result = router.route(task_type="coding")
    assert result["model"] == "qwen3:8b"
    assert result["auto_detected"] is False
