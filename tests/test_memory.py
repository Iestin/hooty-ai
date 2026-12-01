import pytest

from hooty_ai import enhance


@pytest.mark.parametrize(
    ("message", "fact"),
    [
        ("remember that my dog is called Biscuit", "my dog is called Biscuit"),
        ("Please remember I prefer metric units.", "I prefer metric units"),
        ("Do you remember what I said?", None),
        ("I can't remember the name", None),
    ],
)
def test_find_fact_to_remember(message, fact):
    assert enhance.find_fact_to_remember(message) == fact


def ask(client, model, text):
    return client.post(
        "/api/chat", json={"model": model, "messages": [{"role": "user", "content": text}]}
    )


def test_memory_key_is_short_and_readable():
    assert enhance.memory_key("my dog is called Biscuit") == "dog_called_biscuit"


def test_non_tool_model_can_save_on_request(client, ollama, app):
    ollama.reply_text("Got it!")
    message = "Remember that my dog is called Biscuit"
    client.post(
        "/api/chat",
        json={"model": "gemma3:12b", "messages": [{"role": "user", "content": message}]},
    )
    memories = app.extensions["hooty"].toolbox.ctx.memory.all()
    assert [m["value"] for m in memories] == ["my dog is called Biscuit"]
    assert "saved this to memory" in ollama.chat_requests()[0]["messages"][0]["content"]


def test_nothing_saved_without_a_request(client, ollama, app):
    ollama.reply_text("Cute!")
    message = "My dog is called Biscuit"
    client.post(
        "/api/chat",
        json={"model": "gemma3:12b", "messages": [{"role": "user", "content": message}]},
    )
    assert app.extensions["hooty"].toolbox.ctx.memory.all() == []


def test_memory_api(client):
    assert client.post("/api/memory", json={"key": "units", "value": "metric"}).status_code == 200
    assert client.get("/api/memory").get_json()[0]["value"] == "metric"
    assert client.post("/api/memory", json={"key": "", "value": "x"}).status_code == 400
    assert client.delete("/api/memory/units").status_code == 200
    assert client.delete("/api/memory/units").status_code == 404
