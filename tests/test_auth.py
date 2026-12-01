"""Web UI login: what's protected, what stays open, and how sign-in behaves."""

import pytest
from werkzeug.security import generate_password_hash

from hooty_ai.auth import hash_password
from hooty_ai.settings import Settings

from .conftest import PASSWORD


@pytest.mark.parametrize("path", ["/", "/chat/", "/manage"])
def test_pages_redirect_to_login(anonymous, path):
    response = anonymous.get(path)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/models"),
        ("put", "/api/rules"),
        ("get", "/api/memory"),
        ("post", "/api/knowledge"),
        ("get", "/chat/api/chats"),
        ("delete", "/api/models/qwen3:8b"),
    ],
)
def test_management_and_chat_apis_need_login(anonymous, method, path):
    response = getattr(anonymous, method)(path)
    assert response.status_code == 401
    assert response.get_json()["error"] == "Sign in first"


def test_ollama_api_stays_open(anonymous, ollama):
    ollama.reply_text("hi")
    chat = anonymous.post("/api/chat", json={"model": "gemma3:12b", "messages": []})
    assert chat.status_code == 200
    assert anonymous.get("/api/tags").status_code == 200
    assert anonymous.get("/api/health").status_code == 200


def test_sign_in_and_out(anonymous):
    response = anonymous.post("/login", data={"password": PASSWORD, "next": "/manage"})
    assert response.headers["Location"] == "/manage"
    assert anonymous.get("/manage").status_code == 200
    anonymous.post("/logout")
    assert anonymous.get("/manage").status_code == 302


def test_wrong_password(anonymous):
    response = anonymous.post("/login", data={"password": "nope"})
    assert response.status_code == 401
    assert b"Wrong password" in response.data


def test_next_cannot_leave_hooty(anonymous):
    response = anonymous.post("/login", data={"password": PASSWORD, "next": "//evil.example"})
    assert response.headers["Location"] == "/"


def test_repeated_failures_lock_out_briefly(anonymous):
    for _ in range(5):
        anonymous.post("/login", data={"password": "nope"})
    response = anonymous.post("/login", data={"password": PASSWORD})
    assert b"Too many attempts" in response.data
    assert anonymous.get("/manage").status_code == 302


def test_changing_the_password_signs_everyone_out(client, settings):
    assert client.get("/manage").status_code == 200
    settings.set_password_hash(
        generate_password_hash("a brand new password", method="pbkdf2:sha256:1")
    )
    assert client.get("/manage").status_code == 302


def test_password_set_by_another_process_works_without_restart(anonymous, settings):
    # `hooty-ai password` runs as a separate process and only writes hooty.yaml.
    other_process = Settings.load(settings.data_dir, env={})
    other_process.set_password_hash(
        generate_password_hash("set from the terminal", method="pbkdf2:sha256:1")
    )
    response = anonymous.post("/login", data={"password": "set from the terminal"})
    assert response.status_code == 302


def test_no_password_yet_shows_setup(anonymous, settings):
    settings.set_password_hash("")
    page = anonymous.get("/login")
    assert page.status_code == 503
    assert b"hooty-ai password" in page.data
    assert "hooty-ai password" in anonymous.get("/api/models").get_json()["error"]


def test_short_passwords_rejected():
    with pytest.raises(ValueError):
        hash_password("short")


def test_password_is_not_exposed_by_the_settings_api(client):
    assert "auth" not in client.get("/api/rules").get_json()
