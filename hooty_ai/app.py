"""Flask app factory and HTTP routes."""

from __future__ import annotations

import json
from dataclasses import dataclass

from flask import (
    Blueprint,
    Flask,
    Response,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from . import ollama_update, router
from .auth import init_auth
from .chat import ChatService, error_response
from .chat_app import ChatStore, chat_app
from .code.web import code_app, create_code_service
from .knowledge import KnowledgeBase, KnowledgeError
from .ollama import OllamaClient, OllamaError
from .registry import ModelRegistry
from .settings import Settings, SettingsError
from .tools import MemoryStore, ToolBox, ToolContext


@dataclass
class Hooty:
    """Everything the routes need, built once per app (no module-level globals)."""

    settings: Settings
    client: OllamaClient
    registry: ModelRegistry
    toolbox: ToolBox
    chat: ChatService


def create_app(settings: Settings | None = None, client: OllamaClient | None = None) -> Flask:
    settings = settings or Settings.load()
    client = client or OllamaClient(
        settings.get("ollama", "url"), timeout=settings.get("ollama", "timeout")
    )
    memory = MemoryStore(settings.data_dir / "memory.json", settings.get("memory", "max_entries"))
    registry = ModelRegistry(client, settings.data_dir / "models.yaml")
    knowledge = KnowledgeBase(settings.data_dir / "knowledge.db")
    toolbox = ToolBox(ToolContext(settings, memory, knowledge))
    chat = ChatService(settings, client, registry, toolbox)

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    app.extensions["hooty"] = Hooty(settings, client, registry, toolbox, chat)
    app.extensions["hooty_chats"] = ChatStore(settings.data_dir / "chats")
    app.extensions["hooty_code"] = create_code_service(settings)
    init_auth(app, settings.data_dir, settings.get("auth", "session_days"))
    app.register_blueprint(api)
    app.register_blueprint(chat_app)
    app.register_blueprint(code_app)
    return app


MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def hooty() -> Hooty:
    return current_app.extensions["hooty"]


def json_body() -> dict:
    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise BadRequest("Request body must be a JSON object")
    return body


class BadRequest(Exception):
    pass


api = Blueprint("api", __name__)


@api.errorhandler(BadRequest)
def _bad_request(e: BadRequest) -> Response:
    return error_response(str(e), 400)


@api.errorhandler(OllamaError)
def _ollama_error(e: OllamaError) -> Response:
    return error_response(e.message, e.status)


# ── Dashboard and health ─────────────────────────────────────────────


@api.route("/")
def home():
    return redirect(url_for("chat_app.page"))


@api.route("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.svg"), code=301)


@api.route("/help")
def help_page():
    return render_template("help.html", section="help")


@api.route("/manage")
def manage():
    return render_template("manage.html", section="manage")


@api.route("/api/health")
def health():
    state = hooty()
    try:
        state.client.tags()
        ollama_ok = True
    except OllamaError:
        ollama_ok = False
    return jsonify(
        {
            "status": "ok" if ollama_ok else "degraded",
            "ollama": "connected" if ollama_ok else "unreachable",
            "ollama_url": state.client.base_url,
            "models_count": len(state.registry.all()),
        }
    )


# ── Ollama updates ───────────────────────────────────────────────────


@api.route("/api/ollama/update")
def ollama_update_status():
    return jsonify(ollama_update.status(hooty().client))


@api.route("/api/ollama/update", methods=["POST"])
def run_ollama_update():
    client = hooty().client
    if not ollama_update.status(client)["can_update"]:
        return error_response("This Ollama install can't be updated from here", 400)
    try:
        events = ollama_update.start_update(client)
        first = next(events)  # starts the update now, so a busy lock is reported as 409
    except ollama_update.UpdateBusy as e:
        return error_response(str(e), 409)

    def relay():
        yield json.dumps(first) + "\n"
        for event in events:
            yield json.dumps(event) + "\n"

    return Response(relay(), mimetype="application/x-ndjson")


# ── Models ───────────────────────────────────────────────────────────


@api.route("/api/models")
def list_models():
    return jsonify(hooty().registry.all())


@api.route("/api/models/status")
def running_models():
    return jsonify({"models": hooty().client.running()})


@api.route("/api/models/sync", methods=["POST"])
def sync_models():
    state = hooty()
    if not state.registry.sync():
        return error_response("Cannot reach Ollama", 502)
    return jsonify({"ok": True, "count": len(state.registry.all())})


@api.route("/api/models/pull", methods=["POST"])
def pull_model():
    name = str(json_body().get("name", "")).strip()
    if not name:
        return error_response("Model name required")
    upstream = hooty().client.open_stream("POST", "/api/pull", {"model": name, "stream": True})

    def relay():
        try:
            yield from upstream.iter_raw()
        finally:
            upstream.close()

    return Response(relay(), mimetype="application/x-ndjson")


@api.route("/api/models/<path:name>")
def get_model(name: str):
    profile = hooty().registry.get(name)
    if not profile:
        return error_response(f"Model '{name}' not found", 404)
    return jsonify(profile)


@api.route("/api/models/<path:name>", methods=["PATCH"])
def update_model(name: str):
    try:
        updated = hooty().registry.update(name, json_body())
    except ValueError as e:
        return error_response(str(e))
    if updated is None:
        return error_response(f"Model '{name}' not found", 404)
    return jsonify(updated)


@api.route("/api/models/<path:name>", methods=["DELETE"])
def delete_model(name: str):
    hooty().registry.delete(name)
    return jsonify({"ok": True})


# ── Routing and settings ─────────────────────────────────────────────


@api.route("/api/route")
def route_request():
    state = hooty()
    result = router.route(
        state.settings,
        state.registry,
        task_type=request.args.get("task"),
        message=request.args.get("message", ""),
        has_images=request.args.get("images", "false").lower() == "true",
    )
    return jsonify(result)


@api.route("/api/rules")
def get_settings():
    return jsonify(hooty().settings.api_view())


@api.route("/api/rules", methods=["PUT"])
def update_settings():
    try:
        hooty().settings.update_from_api(json_body())
    except SettingsError as e:
        return error_response(str(e))
    return jsonify({"ok": True})


# ── Memory and knowledge base ────────────────────────────────────────


@api.route("/api/memory")
def list_memories():
    return jsonify(hooty().toolbox.ctx.memory.all())


@api.route("/api/memory", methods=["POST"])
def add_memory():
    body = json_body()
    key, value = str(body.get("key", "")), str(body.get("value", ""))
    result = hooty().toolbox.ctx.memory.store(key, value)
    if result.startswith("[Error"):
        return error_response(result.strip("[]"))
    return jsonify({"ok": True, "message": result})


@api.route("/api/memory/<path:key>", methods=["DELETE"])
def delete_memory(key: str):
    if hooty().toolbox.ctx.memory.delete(key) is None:
        return error_response(f"No memory with key '{key}'", 404)
    return jsonify({"ok": True})


@api.route("/api/knowledge")
def list_documents():
    return jsonify(hooty().toolbox.ctx.knowledge.documents())


@api.route("/api/knowledge", methods=["POST"])
def upload_document():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return error_response("Send a file in the 'file' form field")
    try:
        result = hooty().toolbox.ctx.knowledge.add(upload.filename, upload.read())
    except KnowledgeError as e:
        return error_response(str(e))
    return jsonify(result)


@api.route("/api/knowledge/<int:doc_id>", methods=["DELETE"])
def delete_document(doc_id: int):
    if not hooty().toolbox.ctx.knowledge.delete(doc_id):
        return error_response("Document not found", 404)
    return jsonify({"ok": True})


@api.route("/api/knowledge/search")
def search_documents():
    query = request.args.get("q", "")
    return jsonify(hooty().toolbox.ctx.knowledge.search(query))


# ── Ollama-compatible proxy ──────────────────────────────────────────


@api.route("/api/chat", methods=["POST"])
def chat():
    return hooty().chat.chat(json_body())


@api.route("/api/generate", methods=["POST"])
def generate():
    return hooty().chat.generate(json_body())


@api.route("/api/tags")
def tags():
    return jsonify(hooty().client.request_json("GET", "/api/tags"))


@api.route("/api/show", methods=["POST"])
def show():
    return jsonify(hooty().client.request_json("POST", "/api/show", json_body()))


@api.route("/api/version")
def version():
    return jsonify(hooty().client.request_json("GET", "/api/version"))
