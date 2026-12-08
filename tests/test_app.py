"""Dashboard/management API."""


def test_health(client):
    data = client.get("/api/health").get_json()
    assert data["status"] == "ok"
    assert data["models_count"] == 3


def test_health_degraded_when_ollama_down(client, ollama):
    ollama.down = True
    assert client.get("/api/health").get_json()["status"] == "degraded"


def test_home_opens_chat(client):
    response = client.get("/")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/chat/")


def test_pages_render_with_nav(client):
    for path, script in [("/manage", b"static/manage.js"), ("/chat/", b"static/chat.js")]:
        response = client.get(path)
        assert response.status_code == 200
        assert script in response.data
        assert b'class="topnav"' in response.data


def test_unknown_model_returns_404(client):
    assert client.get("/api/models/nope:1b").status_code == 404


def test_patch_saves_notes(client):
    data = client.patch("/api/models/qwen3:8b", json={"notes": "fast"}).get_json()
    assert data["notes"] == "fast"


def test_patch_rejects_detected_fields(client):
    response = client.patch("/api/models/qwen3:8b", json={"capabilities": ["vision"]})
    assert response.status_code == 400


def test_settings_api_round_trip(client):
    client.put("/api/rules", json={"user": {"name": "Sam"}})
    assert client.get("/api/rules").get_json()["user"]["name"] == "Sam"


def test_settings_api_cannot_enable_python(client):
    response = client.put("/api/rules", json={"python": {"enabled": True}})
    assert response.status_code == 400


def test_invalid_json_body(client):
    response = client.post("/api/chat", data="not json", content_type="application/json")
    assert response.status_code == 400


def test_delete_model(client, ollama):
    assert client.delete("/api/models/gemma3:12b").get_json() == {"ok": True}
    assert "gemma3:12b" not in ollama.models


def test_help_page(client, anonymous):
    page = client.get("/help")
    assert page.status_code == 200
    assert b'id="tools"' in page.data
    assert b"Dry run" in page.data
    assert b'id="code-chat"' in page.data and b'id="reviews"' in page.data
    assert anonymous.get("/help").status_code == 302  # behind the login like other pages


def test_favicon_linked_and_served_without_login(app, client):
    assert b"favicon.svg" in client.get("/manage").data
    anonymous = app.test_client()
    assert b"favicon.svg" in anonymous.get("/login").data
    response = anonymous.get("/favicon.ico")
    assert response.status_code == 301
    assert anonymous.get(response.headers["Location"]).status_code == 200
