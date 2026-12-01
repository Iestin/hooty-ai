"""Proxy tests with a fake Ollama: we replace the two functions that do HTTP."""

from __future__ import annotations

import json

import pytest

import proxy


@pytest.fixture
def fake_ollama(monkeypatch):
    """Record what would be sent to Ollama, and reply with scripted responses."""
    sent = {"json_calls": [], "forwarded": []}
    replies: list[dict] = []

    def call_json(path, body):
        sent["json_calls"].append(json.loads(json.dumps(body)))  # deep copy
        return replies.pop(0)

    def forward(path, body, stream, method="POST"):
        sent["forwarded"].append(body)
        return proxy.Response("{}", content_type="application/json")

    monkeypatch.setattr(proxy, "_call_ollama_json", call_json)
    monkeypatch.setattr(proxy, "_forward_to_ollama", forward)
    return sent, replies


def _chat(model, text, **extra):
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}


def test_injects_system_prompt(fake_ollama, add_model):
    sent, _ = fake_ollama
    add_model("gemma3:12b", ["chat"])
    proxy.proxy_chat(_chat("gemma3:12b", "hello"))
    messages = sent["forwarded"][0]["messages"]
    assert messages[0]["role"] == "system"
    assert "helpful AI assistant" in messages[0]["content"]


def test_keeps_client_system_prompt(fake_ollama, add_model):
    sent, _ = fake_ollama
    add_model("gemma3:12b", ["chat"])
    body = _chat("gemma3:12b", "hi")
    body["messages"].insert(0, {"role": "system", "content": "Talk like a pirate."})
    proxy.proxy_chat(body)
    assert "Talk like a pirate." in sent["forwarded"][0]["messages"][0]["content"]


def test_rejects_images_for_non_vision_model(fake_ollama, add_model):
    add_model("gemma3:12b", ["chat"])
    body = _chat("gemma3:12b", "what is this?")
    body["messages"][0]["images"] = ["base64data"]
    response = proxy.proxy_chat(body)
    assert response.status_code == 400
    assert "does not support vision" in response.get_data(as_text=True)


def test_tool_loop_runs_tool_and_returns_answer(fake_ollama, add_model):
    sent, replies = fake_ollama
    add_model("qwen3:8b", ["chat", "tool_calling"])
    replies.extend(
        [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "calculate", "arguments": {"expression": "17*23"}}}
                    ],
                }
            },
            {"message": {"role": "assistant", "content": "391"}, "done": True},
        ]
    )
    response = proxy.proxy_chat(_chat("qwen3:8b", "what is 17*23?"))

    assert response.get_json()["message"]["content"] == "391"
    second_call_messages = sent["json_calls"][1]["messages"]
    assert second_call_messages[-1] == {"role": "tool", "content": "17*23 = 391"}


def test_tool_loop_reports_hallucinated_tool(fake_ollama, add_model):
    sent, replies = fake_ollama
    add_model("qwen3:8b", ["chat", "tool_calling"])
    replies.extend(
        [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "launch_rocket", "arguments": {}}}],
                }
            },
            {"message": {"role": "assistant", "content": "Sorry."}, "done": True},
        ]
    )
    proxy.proxy_chat(_chat("qwen3:8b", "launch it"))
    tool_msg = sent["json_calls"][1]["messages"][-1]
    assert "does not exist" in tool_msg["content"]


def test_auto_enhance_injects_calculation(fake_ollama, add_model):
    sent, _ = fake_ollama
    add_model("gemma3:12b", ["chat"])
    proxy.proxy_chat(_chat("gemma3:12b", "what is 12 * 12?"))
    assert "12 * 12 = 144" in sent["forwarded"][0]["messages"][0]["content"]


def test_model_parameter_defaults_are_applied(fake_ollama, add_model):
    sent, _ = fake_ollama
    add_model("gemma3:12b", ["chat"], parameters={"temperature": 0.2})
    proxy.proxy_chat(_chat("gemma3:12b", "hi"))
    assert sent["forwarded"][0]["options"]["temperature"] == 0.2
