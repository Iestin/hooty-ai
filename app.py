"""hooty-ai — Centralized Model Management Service.

Flask app: API routes + dashboard at port 7840.
Sits between Ollama clients (chat UIs, Code Conductor, etc.) and Ollama.
"""

from __future__ import annotations

import logging

from flask import Flask, jsonify, render_template, request

import models
import proxy
import router
import rules
from config import HOST, OLLAMA_BASE, PORT

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
log = logging.getLogger("hooty-ai")

app = Flask(__name__)


# ── Dashboard ────────────────────────────────────────────────────────


@app.route("/")
def dashboard():
    return render_template("index.html")


# ── Health ───────────────────────────────────────────────────────────


@app.route("/api/health")
def health():
    ollama_ok = bool(models.fetch_ollama_models())
    active = models.get_all()
    return jsonify(
        {
            "status": "ok" if ollama_ok else "degraded",
            "ollama": "connected" if ollama_ok else "unreachable",
            "ollama_url": OLLAMA_BASE,
            "models_count": len(active),
        }
    )


# ── Model Management ────────────────────────────────────────────────


@app.route("/api/models")
def api_models():
    all_models = models.get_all()
    result = {}
    for name, profile in all_models.items():
        # Strip internal metadata from API response
        clean = {k: v for k, v in profile.items() if not k.startswith("_")}
        result[name] = clean
    return jsonify(result)


@app.route("/api/models/<path:name>")
def api_model_get(name: str):
    profile = models.get(name)
    if not profile:
        return jsonify({"error": f"Model '{name}' not found"}), 404
    clean = {k: v for k, v in profile.items() if not k.startswith("_")}
    return jsonify(clean)


@app.route("/api/models/<path:name>", methods=["PATCH"])
def api_model_update(name: str):
    body = request.get_json(force=True)
    updated = models.update(name, body)
    if not updated:
        return jsonify({"error": f"Model '{name}' not found"}), 404
    clean = {k: v for k, v in updated.items() if not k.startswith("_")}
    return jsonify(clean)


@app.route("/api/models/pull", methods=["POST"])
def api_model_pull():
    body = request.get_json(force=True)
    name = body.get("name", "").strip()
    if not name:
        return jsonify({"error": "Model name required"}), 400
    return proxy.proxy_pull({"name": name, "stream": True})


@app.route("/api/models/<path:name>", methods=["DELETE"])
def api_model_delete(name: str):
    success = models.delete(name)
    if success:
        return jsonify({"ok": True})
    return jsonify({"error": f"Failed to delete '{name}'"}), 500


@app.route("/api/models/status")
def api_models_status():
    running = models.fetch_running_models()
    return jsonify({"models": running})


@app.route("/api/models/sync", methods=["POST"])
def api_models_sync():
    """Force re-sync with Ollama."""
    synced = models.sync_with_ollama()
    active = {k: v for k, v in synced.items() if not v.get("_removed")}
    return jsonify({"ok": True, "count": len(active)})


# ── Routing ──────────────────────────────────────────────────────────


@app.route("/api/route")
def api_route():
    task_type = request.args.get("task", None)
    message = request.args.get("message", "")
    has_images = request.args.get("images", "false").lower() == "true"
    result = router.route(task_type=task_type, message=message, has_images=has_images)
    return jsonify(result)


# ── Rules ────────────────────────────────────────────────────────────


@app.route("/api/rules")
def api_rules_get():
    return jsonify(rules.get())


@app.route("/api/rules", methods=["PUT"])
def api_rules_update():
    body = request.get_json(force=True)
    rules.save(body)
    return jsonify({"ok": True})


# ── Proxy (Ollama-compatible) ────────────────────────────────────────


@app.route("/api/chat", methods=["POST"])
def api_chat():
    body = request.get_json(force=True)
    return proxy.proxy_chat(body)


@app.route("/api/generate", methods=["POST"])
def api_generate():
    body = request.get_json(force=True)
    return proxy.proxy_generate(body)


@app.route("/api/tags")
def api_tags():
    return proxy.proxy_tags()


@app.route("/api/show", methods=["POST"])
def api_show():
    body = request.get_json(force=True)
    return proxy.proxy_show(body)


# ── Startup ──────────────────────────────────────────────────────────


def init_app():
    """Initialize registries on startup."""
    log.info("Initializing hooty-ai...")
    rules.load()
    models.init()
    log.info("Ready. Ollama: %s", OLLAMA_BASE)


if __name__ == "__main__":
    init_app()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
