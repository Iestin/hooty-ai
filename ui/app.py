#!/usr/bin/env python3
"""Ollama Chat — persistent chat UI for local Ollama models."""
from __future__ import annotations

import glob
import json
import os
import secrets
import urllib.request
from datetime import datetime
from flask import Flask, render_template, request, Response, stream_with_context, jsonify

app = Flask(__name__)

CHATS_DIR = os.path.expanduser("~/ollama-chat/chats")
OLLAMA_BASE = "http://localhost:11434"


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
            # Strip messages for list view
            chats.append({k: v for k, v in data.items() if k != "messages"})
        except (json.JSONDecodeError, IOError):
            continue
    chats.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
    return chats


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
        "id":         _new_id(),
        "title":      body.get("title", "New Chat"),
        "model":      body.get("model", ""),
        "messages":   [],
        "created_at": now,
        "updated_at": now,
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


@app.route("/api/chats/<chat_id>/message", methods=["POST"])
def api_chat_message(chat_id):
    chat = _load_chat(chat_id)
    if not chat:
        return jsonify({"error": "Not found"}), 404

    body    = request.get_json(force=True)
    content = (body.get("content") or "").strip()
    if not content:
        return jsonify({"error": "Empty message"}), 400

    model = body.get("model") or chat.get("model") or ""
    if model:
        chat["model"] = model

    now = datetime.now().isoformat()
    chat["messages"].append({"role": "user", "content": content, "ts": now})

    # Auto-title from first message
    if chat["title"] == "New Chat" and len(chat["messages"]) == 1:
        chat["title"] = content[:72] + ("…" if len(content) > 72 else "")

    chat["updated_at"] = now
    _save_chat(chat)

    messages = chat["messages"]

    def generate():
        tokens: list[str] = []

        try:
            payload = json.dumps({
                "model":    model,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                "stream":   True,
            }).encode()
            req = urllib.request.Request(
                f"{OLLAMA_BASE}/api/chat",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=300) as resp:
                for raw in resp:
                    raw = raw.decode().strip()
                    if not raw:
                        continue
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    token = chunk.get("message", {}).get("content", "")
                    if token:
                        tokens.append(token)
                        yield f"data: {json.dumps({'token': token})}\n\n"
                    if chunk.get("done"):
                        break
        except Exception as e:
            err = f"[Ollama error: {e}]"
            tokens.append(err)
            yield f"data: {json.dumps({'token': err})}\n\n"

        # Persist assistant reply
        assistant_text = "".join(tokens)
        now2 = datetime.now().isoformat()
        chat["messages"].append({"role": "assistant", "content": assistant_text, "ts": now2})
        chat["updated_at"] = now2
        _save_chat(chat)

        yield f"data: {json.dumps({'done': True, 'title': chat['title']})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7843, debug=False, threaded=True)
