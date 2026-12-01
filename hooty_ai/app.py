"""Flask app factory and HTTP routes."""

from __future__ import annotations

from dataclasses import dataclass

from flask import Blueprint, Flask, Response, current_app, jsonify, render_template, request

from . import router
from .chat import ChatService, error_response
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
    toolbox = ToolBox(ToolContext(settings, memory))
    chat = ChatService(settings, client, registry, toolbox)

    app = Flask(__name__)
    app.extensions["hooty"] = Hooty(settings, client, registry, toolbox, chat)
    app.register_blueprint(api)
    return app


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
def dashboard():
    return render_template("index.html")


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
