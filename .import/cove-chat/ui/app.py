#!/usr/bin/env python3
"""Cove Chat — persistent chat UI for local Ollama models."""
from __future__ import annotations

import glob
import json
import os
import secrets
import threading
import urllib.request
from datetime import datetime

from flask import Flask, render_template, request, Response, stream_with_context, jsonify

from config import OLLAMA_BASE, CHATS_DIR
from ollama_client import chat_with_tools, generate_title

app = Flask(__name__)


# ── helpers ───────────────────────────────────────────────────────────────────

def _chat_path(chat_id: str) -> str:
    return os.path.join(CHATS_DIR, f"{chat_id}.json")


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def _load_chat(chat_id: str) -> dict | None:
    path = _chat_path(chat_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def _save_chat(chat: dict) -> None:
    os.makedirs(CHATS_DIR, exist_ok=True)
    with open(_chat_path(chat["id"]), "w") as f:
        json.dump(chat, f, indent=2)


def _all_chats() -> list[dict]:
    os.makedirs(CHATS_DIR, exist_ok=True)
    chats = []
    for path in glob.glob(os.path.join(CHATS_DIR, "*.json")):
        try:
            with open(path) as f:
                data = json.load(f)
            chats.append({k: v for k, v in data.items() if k != "messages"})
        except (json.JSONDecodeError, IOError):
            continue
    chats.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
    return chats


def _build_ollama_messages(messages: list[dict]) -> list[dict]:
    """Build Ollama-compatible message list from chat history."""
    ollama_msgs = []
    for m in messages:
        om = {"role": m["role"], "content": m["content"]}
        if m.get("images"):
            om["images"] = [img["b64"] for img in m["images"]]
        ollama_msgs.append(om)
    return ollama_msgs


def _get_memory_context() -> str:
    """Retrieve relevant memories for the system prompt."""
    try:
        from memory import get_recent_memories
        return get_recent_memories()
    except Exception:
        return ""


def _auto_title_async(chat_id: str, model: str, user_msg: str, assistant_msg: str):
    """Generate a smart title in a background thread."""
    def _do():
        title = generate_title(model, user_msg, assistant_msg)
        if title:
            chat = _load_chat(chat_id)
            if chat and chat.get("title") in ("New Chat", user_msg[:72], user_msg[:72] + "…"):
                chat["title"] = title
                _save_chat(chat)
    threading.Thread(target=_do, daemon=True).start()


# ── routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/help")
def help_page():
    return render_template("help.html")


@app.route("/api/models")
def api_models():
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=3) as resp:
            data = json.loads(resp.read())
        names = sorted(m["name"] for m in data.get("models", []))
        return jsonify(names)
    except Exception:
        return jsonify([])


@app.route("/api/chats")
def api_chats_list():
    return jsonify(_all_chats())


@app.route("/api/chats", methods=["POST"])
def api_chat_create():
    body = request.get_json(force=True)
    now = datetime.now().isoformat()
    chat = {
        "id":           _new_id(),
        "title":        body.get("title", "New Chat"),
        "model":        body.get("model", ""),
        "tools_enabled": True,
        "messages":     [],
        "created_at":   now,
        "updated_at":   now,
    }
    _save_chat(chat)
    return jsonify(chat)


@app.route("/api/chats/<chat_id>")
def api_chat_get(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404
    return jsonify(chat)


@app.route("/api/chats/<chat_id>", methods=["DELETE"])
def api_chat_delete(chat_id):
    try:
        os.remove(_chat_path(chat_id))
    except FileNotFoundError:
        pass
    return jsonify({"ok": True})


@app.route("/api/chats/<chat_id>/title", methods=["PATCH"])
def api_chat_rename(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404
    body = request.get_json(force=True)
    chat["title"] = (body.get("title") or "").strip() or chat["title"]
    _save_chat(chat)
    return jsonify({"ok": True})


@app.route("/api/chats/<chat_id>/settings", methods=["PATCH"])
def api_chat_settings(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404
    body = request.get_json(force=True)
    if "tools_enabled" in body:
        chat["tools_enabled"] = bool(body["tools_enabled"])
    # Backward compat: web_search maps to tools_enabled
    if "web_search" in body:
        chat["tools_enabled"] = bool(body["web_search"])
    _save_chat(chat)
    return jsonify({"ok": True})


@app.route("/api/chats/<chat_id>/message", methods=["POST"])
def api_chat_message(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404

    # Accept multipart (with files) or plain JSON
    ct = request.content_type or ""
    if "multipart" in ct:
        content        = (request.form.get("content") or "").strip()
        model          = (request.form.get("model") or "").strip()
        tools_on       = request.form.get("tools_enabled", request.form.get("web_search")) == "true"
        uploaded_files = request.files.getlist("files")
    else:
        body           = request.get_json(force=True)
        content        = (body.get("content") or "").strip()
        model          = (body.get("model") or "").strip()
        tools_on       = bool(body.get("tools_enabled", body.get("web_search", True)))
        uploaded_files = []

    # Process attachments
    images     = []
    file_names = []
    extra_text = ""

    for f in uploaded_files:
        mime = f.content_type or "application/octet-stream"
        if mime.startswith("image/"):
            data = f.read()
            if len(data) > 20 * 1024 * 1024:
                continue
            images.append({"b64": __import__("base64").b64encode(data).decode(), "mime": mime})
        else:
            try:
                text = f.read(512 * 1024).decode("utf-8", errors="replace")
                file_names.append(f.filename)
                extra_text += f"\n\n--- {f.filename} ---\n{text}"
            except Exception:
                file_names.append(f.filename)

    if not content and not images and not file_names:
        return jsonify({"error": "Empty message"}), 400

    model = model or chat.get("model") or ""
    if model:
        chat["model"] = model

    chat["tools_enabled"] = tools_on

    effective_content = content + extra_text

    now = datetime.now().isoformat()
    chat["messages"].append({
        "role":            "user",
        "content":         effective_content,
        "display_content": content,
        "images":          images,
        "file_names":      file_names,
        "ts":              now,
    })

    # Auto-title from first message (quick fallback, replaced by smart title later)
    is_first_message = chat["title"] == "New Chat" and len(chat["messages"]) == 1
    if is_first_message:
        title_src = content or (file_names[0] if file_names else "Image")
        chat["title"] = title_src[:72] + ("…" if len(title_src) > 72 else "")

    chat["updated_at"] = now
    _save_chat(chat)

    messages = chat["messages"]
    ollama_msgs = _build_ollama_messages(messages)
    memory_context = _get_memory_context()

    def generate():
        tokens: list[str] = []

        try:
            gen = chat_with_tools(
                model=chat["model"],
                messages=ollama_msgs,
                tools_enabled=tools_on,
                memory_context=memory_context,
            )
            for sse_line in gen:
                yield sse_line
                # Capture tokens for saving
                if sse_line.startswith("data: "):
                    try:
                        d = json.loads(sse_line[6:].strip())
                        if "token" in d:
                            tokens.append(d["token"])
                    except (json.JSONDecodeError, KeyError):
                        pass
        except Exception as e:
            err = f"[Ollama error: {e}]"
            tokens.append(err)
            yield f"data: {json.dumps({'token': err})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"

        # Persist assistant reply
        assistant_text = "".join(tokens)
        now2 = datetime.now().isoformat()
        chat["messages"].append({
            "role": "assistant",
            "content": assistant_text,
            "images": [],
            "file_names": [],
            "ts": now2,
        })
        chat["updated_at"] = now2
        _save_chat(chat)

        # Smart auto-title for first message
        if is_first_message and assistant_text:
            _auto_title_async(chat["id"], chat["model"], content, assistant_text)

        # Extract memories in background
        try:
            from memory import extract_memories_async
            extract_memories_async(chat["model"], content, assistant_text)
        except Exception:
            pass

        yield f"data: {json.dumps({'done': True, 'title': chat['title']})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/chats/<chat_id>/retry", methods=["POST"])
def api_chat_retry(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404

    messages = chat["messages"]

    # Strip trailing assistant message
    if messages and messages[-1]["role"] == "assistant":
        messages.pop()
        chat["messages"] = messages
        _save_chat(chat)

    if not messages or messages[-1]["role"] != "user":
        return jsonify({"error": "No user message to retry"}), 400

    ollama_msgs = _build_ollama_messages(messages)
    tools_on = chat.get("tools_enabled", True)
    memory_context = _get_memory_context()

    def generate():
        tokens: list[str] = []

        try:
            gen = chat_with_tools(
                model=chat["model"],
                messages=ollama_msgs,
                tools_enabled=tools_on,
                memory_context=memory_context,
            )
            for sse_line in gen:
                yield sse_line
                if sse_line.startswith("data: "):
                    try:
                        d = json.loads(sse_line[6:].strip())
                        if "token" in d:
                            tokens.append(d["token"])
                    except (json.JSONDecodeError, KeyError):
                        pass
        except Exception as e:
            err = f"[Ollama error: {e}]"
            tokens.append(err)
            yield f"data: {json.dumps({'token': err})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"

        assistant_text = "".join(tokens)
        now2 = datetime.now().isoformat()
        chat["messages"].append({
            "role": "assistant",
            "content": assistant_text,
            "images": [],
            "file_names": [],
            "ts": now2,
        })
        chat["updated_at"] = now2
        _save_chat(chat)

        yield f"data: {json.dumps({'done': True, 'title': chat['title']})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Memory routes ─────────────────────────────────────────────────────────────

@app.route("/api/memory")
def api_memory_list():
    try:
        from memory import list_memories
        return jsonify(list_memories())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/memory/<int:memory_id>", methods=["DELETE"])
def api_memory_delete(memory_id):
    try:
        from memory import delete_memory
        delete_memory(memory_id)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Chat search ───────────────────────────────────────────────────────────────

@app.route("/api/chats/search")
def api_chats_search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        from memory import search_chats
        return jsonify(search_chats(q))
    except Exception:
        # Fallback: simple substring search
        results = []
        for chat_summary in _all_chats():
            chat = _load_chat(chat_summary["id"])
            if not chat:
                continue
            for m in chat.get("messages", []):
                content = m.get("display_content") or m.get("content", "")
                if q.lower() in content.lower():
                    results.append({
                        "chat_id": chat["id"],
                        "title": chat["title"],
                        "snippet": content[:150],
                        "updated_at": chat["updated_at"],
                    })
                    break
        return jsonify(results[:20])


# ── Knowledge base routes ─────────────────────────────────────────────────────

@app.route("/knowledge")
def knowledge_page():
    return render_template("knowledge.html")


@app.route("/api/knowledge/documents")
def api_knowledge_docs():
    try:
        from knowledge import list_documents
        return jsonify(list_documents())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/knowledge/upload", methods=["POST"])
def api_knowledge_upload():
    try:
        from knowledge import ingest_file
        uploaded = request.files.getlist("files")
        results = []
        for f in uploaded:
            result = ingest_file(f.filename, f.read())
            results.append(result)
        return jsonify(results)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/knowledge/<int:doc_id>", methods=["DELETE"])
def api_knowledge_delete(doc_id):
    try:
        from knowledge import delete_document
        delete_document(doc_id)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/knowledge/reindex", methods=["POST"])
def api_knowledge_reindex():
    try:
        from knowledge import reindex_all
        reindex_all()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7843, debug=False, threaded=True)
