"""The Chat app: chat storage, streaming replies, tool activity, and attachments."""

import io
import json

import pytest


def events(response) -> list[dict]:
    lines = response.get_data(as_text=True).split("\n\n")
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]


def text_of(evts) -> str:
    return "".join(e.get("token", "") for e in evts)


@pytest.fixture
def chat_id(client):
    return client.post("/chat/api/chats", json={"model": "gemma3:12b"}).get_json()["id"]


def send(client, chat_id, text, **form):
    data = {"content": text, "model": form.pop("model", "gemma3:12b"), **form}
    response = client.post(f"/chat/api/chats/{chat_id}/message", data=data)
    response.get_data()  # read the whole stream, as a browser would
    return response


# ── Storage ───────────────────────────────────────────────────────────


def test_create_list_rename_delete(client, chat_id):
    assert client.get("/chat/api/chats").get_json()[0]["id"] == chat_id
    renamed = client.patch(f"/chat/api/chats/{chat_id}", json={"title": "Dogs"}).get_json()
    assert renamed["title"] == "Dogs"
    assert client.delete(f"/chat/api/chats/{chat_id}").status_code == 200
    assert client.get(f"/chat/api/chats/{chat_id}").status_code == 404


@pytest.mark.parametrize("bad_id", ["..", "..%2F..%2Fhooty", "abc", "20260101-000000-zzzzzz"])
def test_rejects_ids_that_could_escape_the_folder(client, bad_id):
    assert client.get(f"/chat/api/chats/{bad_id}").status_code == 404


def test_empty_message_rejected(client, chat_id):
    assert send(client, chat_id, "").status_code == 400


# ── Replies ───────────────────────────────────────────────────────────


def test_streams_and_saves_reply(client, ollama, chat_id):
    ollama.reply_text("Hel", "lo!")
    evts = events(send(client, chat_id, "hi there"))
    assert text_of(evts) == "Hello!"
    assert evts[-1]["done"] is True
    chat = client.get(f"/chat/api/chats/{chat_id}").get_json()
    assert [m["role"] for m in chat["messages"]] == ["user", "assistant"]
    assert chat["messages"][1]["content"] == "Hello!"
    assert chat["title"] == "hi there"  # placeholder until the model suggests a title


def test_shows_tool_activity(client, ollama, chat_id):
    ollama.reply_tool_call("calculate", {"expression": "6*7"})
    ollama.reply_text("42")
    evts = events(send(client, chat_id, "6*7?", model="qwen3:8b"))
    assert evts[0] == {"tool_call": {"name": "calculate", "args": {"expression": "6*7"}}}
    assert evts[1]["tool_result"]["result"] == "6*7 = 42"
    assert text_of(evts) == "42"
    saved = client.get(f"/chat/api/chats/{chat_id}").get_json()["messages"][-1]
    assert saved["tools"] == [{"name": "calculate", "result": "6*7 = 42"}]


def test_tools_toggle_off(client, ollama, chat_id):
    ollama.reply_text("ok")
    send(client, chat_id, "6*7?", model="qwen3:8b", tools_enabled="false")
    assert "tools" not in ollama.chat_requests()[0]


def test_thinking_is_wrapped_for_the_page(client, ollama, chat_id):
    ollama.chat_replies.append(
        [
            {"message": {"role": "assistant", "content": "", "thinking": "hmm"}},
            {"message": {"role": "assistant", "content": "Yes."}, "done": True},
        ]
    )
    assert text_of(events(send(client, chat_id, "?"))) == "<think>hmm</think>Yes."


def test_old_thinking_is_not_sent_back_to_the_model(client, ollama, chat_id):
    ollama.chat_replies.append(
        [
            {"message": {"role": "assistant", "content": "", "thinking": "secret"}},
            {"message": {"role": "assistant", "content": "A"}, "done": True},
        ]
    )
    send(client, chat_id, "first")
    ollama.reply_text("B")
    send(client, chat_id, "second")
    history = next(r for r in ollama.chat_requests() if r["messages"][-1]["content"] == "second")
    assert {"role": "assistant", "content": "A"} in history["messages"]


def test_vision_error_is_reported_before_streaming(client, chat_id):
    picture = (io.BytesIO(b"\x89PNG..."), "cat.png", "image/png")
    response = client.post(
        f"/chat/api/chats/{chat_id}/message",
        data={"content": "what is this?", "model": "qwen3:8b", "files": picture},
    )
    assert response.status_code == 400
    assert "does not support images" in response.get_json()["error"]


def test_images_and_text_files_are_attached(client, ollama, chat_id):
    ollama.reply_text("A cat and a note.")
    files = [
        (io.BytesIO(b"\x89PNG..."), "cat.png", "image/png"),
        (io.BytesIO(b"buy milk"), "todo.txt", "text/plain"),
    ]
    client.post(
        f"/chat/api/chats/{chat_id}/message",
        data={"content": "look", "model": "gemma3:12b", "files": files},
    )
    sent = ollama.chat_requests()[0]["messages"][-1]
    assert len(sent["images"]) == 1
    assert "buy milk" in sent["content"]


def test_retry_replaces_last_answer(client, ollama, chat_id):
    ollama.reply_text("first try")
    send(client, chat_id, "hi")
    ollama.reply_text("second try")
    evts = events(client.post(f"/chat/api/chats/{chat_id}/retry"))
    assert text_of(evts) == "second try"
    messages = client.get(f"/chat/api/chats/{chat_id}").get_json()["messages"]
    assert [m["content"] for m in messages] == ["hi", "second try"]


def test_ollama_failure_shows_in_chat(client, ollama, chat_id):
    ollama.down = True
    response = send(client, chat_id, "hi")
    assert response.status_code == 200  # the stream starts, then reports the error
    assert "Cannot reach Ollama" in text_of(events(response))


def test_search_finds_message_text(client, ollama, chat_id):
    ollama.reply_text("Biscuit is a good dog.")
    send(client, chat_id, "tell me about my dog")
    results = client.get("/chat/api/chats/search?q=biscuit").get_json()
    assert results[0]["chat_id"] == chat_id
    assert "Biscuit" in results[0]["snippet"]
