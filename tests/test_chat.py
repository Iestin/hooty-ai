"""The chat pipeline, end to end through Flask, against the fake Ollama."""

import json


def chat(client, model, text, **extra):
    body = {"model": model, "messages": [{"role": "user", "content": text}], **extra}
    return client.post("/api/chat", json=body)


def stream_lines(response):
    return [json.loads(line) for line in response.get_data(as_text=True).splitlines()]


# ── Plain requests ────────────────────────────────────────────────────


def test_injects_system_prompt(client, ollama):
    ollama.reply_text("hi")
    chat(client, "gemma3:12b", "hello")
    first = ollama.chat_requests()[0]["messages"][0]
    assert first["role"] == "system"
    assert "helpful AI assistant" in first["content"]


def test_merges_with_client_system_prompt(client, ollama):
    ollama.reply_text("arr")
    body = {
        "model": "gemma3:12b",
        "messages": [
            {"role": "system", "content": "Talk like a pirate."},
            {"role": "user", "content": "hi"},
        ],
    }
    client.post("/api/chat", json=body)
    messages = ollama.chat_requests()[0]["messages"]
    assert "Talk like a pirate." in messages[0]["content"]
    assert [m["role"] for m in messages] == ["system", "user"]


def test_streams_chunks_as_ndjson(client, ollama):
    ollama.reply_text("Hel", "lo")
    response = chat(client, "gemma3:12b", "hi")
    assert response.mimetype == "application/x-ndjson"
    lines = stream_lines(response)
    assert "".join(c["message"]["content"] for c in lines) == "Hello"
    assert lines[-1]["done"] is True


def test_non_streaming_merges_into_one_reply(client, ollama):
    ollama.reply_text("Hel", "lo")
    data = chat(client, "gemma3:12b", "hi", stream=False).get_json()
    assert data["message"] == {"role": "assistant", "content": "Hello"}
    assert data["done"] is True


def test_model_defaults_applied(client, ollama, app):
    app.extensions["hooty"].registry.update("gemma3:12b", {"parameters": {"temperature": 0.2}})
    ollama.reply_text("ok")
    chat(client, "gemma3:12b", "hi")
    assert ollama.chat_requests()[0]["options"]["temperature"] == 0.2


def test_ollama_down_returns_502(client, ollama):
    ollama.down = True
    response = chat(client, "gemma3:12b", "hi")
    assert response.status_code == 502
    assert "Cannot reach Ollama" in response.get_json()["error"]


def test_rejects_non_list_messages(client):
    response = client.post("/api/chat", json={"model": "x", "messages": "hi"})
    assert response.status_code == 400


# ── Vision ────────────────────────────────────────────────────────────


def test_rejects_images_for_non_vision_model(client):
    body = {"model": "qwen3:8b", "messages": [{"role": "user", "content": "?", "images": ["x"]}]}
    response = client.post("/api/chat", json=body)
    assert response.status_code == 400
    assert "gemma3:12b" in response.get_json()["error"]  # suggests a vision model


def test_allows_images_for_detected_vision_model(client, ollama):
    ollama.reply_text("a cat")
    body = {"model": "gemma3:12b", "messages": [{"role": "user", "content": "?", "images": ["x"]}]}
    assert client.post("/api/chat", json=body).status_code == 200


# ── Tool loop (models with native tool calling) ───────────────────────


def test_tool_loop_runs_tool_and_streams_answer(client, ollama):
    ollama.reply_tool_call("calculate", {"expression": "17*23"})
    ollama.reply_text("It is ", "391.")
    lines = stream_lines(chat(client, "qwen3:8b", "what is 17*23?"))

    assert "".join(c["message"]["content"] for c in lines) == "It is 391."
    assert sum(1 for c in lines if c.get("done")) == 1  # the tool round's "done" is hidden
    second_request = ollama.chat_requests()[1]
    assert second_request["messages"][-1] == {
        "role": "tool",
        "tool_name": "calculate",
        "content": "17*23 = 391",
    }


def test_tool_loop_offers_only_enabled_tools(client, ollama):
    ollama.reply_text("ok")
    chat(client, "qwen3:8b", "hi")
    offered = [t["function"]["name"] for t in ollama.chat_requests()[0]["tools"]]
    assert "calculate" in offered
    assert "python_execute" not in offered


def test_tool_loop_reports_unknown_tool(client, ollama):
    ollama.reply_tool_call("launch_rocket", {})
    ollama.reply_text("Sorry.")
    chat(client, "qwen3:8b", "launch it")
    assert "does not exist" in ollama.chat_requests()[1]["messages"][-1]["content"]


def test_repeated_tool_call_forces_an_answer(client, ollama):
    ollama.reply_tool_call("calculate", {"expression": "1+1"})
    ollama.reply_tool_call("calculate", {"expression": "1+1"})
    ollama.reply_text("2")
    chat(client, "qwen3:8b", "1+1?")
    third = ollama.chat_requests()[2]
    assert "tools" not in third


def test_last_round_has_no_tools(client, ollama, settings):
    settings._values["tools"]["max_rounds"] = 1
    ollama.reply_tool_call("calculate", {"expression": "2+2"})
    ollama.reply_text("4")
    chat(client, "qwen3:8b", "2+2?")
    assert "tools" in ollama.chat_requests()[0]
    assert "tools" not in ollama.chat_requests()[1]


def test_client_tools_pass_through_untouched(client, ollama):
    their_tool = {"type": "function", "function": {"name": "git_status", "parameters": {}}}
    ollama.reply_tool_call("git_status", {})
    data = chat(client, "qwen3:8b", "status?", tools=[their_tool], stream=False).get_json()
    assert ollama.chat_requests()[0]["tools"] == [their_tool]
    assert data["message"]["tool_calls"][0]["function"]["name"] == "git_status"


# ── Context injection (models without tool calling) ───────────────────


def test_injects_calculation_for_non_tool_model(client, ollama):
    ollama.reply_text("144")
    chat(client, "gemma3:12b", "what is 12 * 12?")
    system = ollama.chat_requests()[0]["messages"][0]["content"]
    assert "12 * 12 = 144" in system
    assert "tools" not in ollama.chat_requests()[0]


def test_injects_requested_file(client, ollama, allowed_dir):
    (allowed_dir / "todo.txt").write_text("buy milk")
    ollama.reply_text("milk")
    chat(client, "gemma3:12b", f"read {allowed_dir}/todo.txt")
    assert "buy milk" in ollama.chat_requests()[0]["messages"][0]["content"]


def test_tools_master_switch(client, ollama, settings):
    settings._values["tools"]["enabled"] = False
    ollama.reply_text("ok")
    chat(client, "qwen3:8b", "what is 12 * 12?")
    request = ollama.chat_requests()[0]
    assert "tools" not in request
    assert "Calculation" not in request["messages"][0]["content"]


# ── /api/generate ─────────────────────────────────────────────────────


def test_generate_adds_system_prompt(client, ollama):
    ollama.chat_replies.append([{"response": "Hi", "done": False}, {"response": "!", "done": True}])
    data = client.post(
        "/api/generate", json={"model": "gemma3:12b", "prompt": "hi", "stream": False}
    ).get_json()
    assert data["response"] == "Hi!"
    sent = next(body for path, body in ollama.requests if path == "/api/generate")
    assert "helpful AI assistant" in sent["system"]
