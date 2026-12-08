"""Password login for Hooty's web UI.

Chat, Code, Manage, and their APIs need a signed-in session. The Ollama-compatible endpoints
stay open, because Ollama apps can't send credentials. The password is set from the
server's terminal with `hooty-ai password`, so nobody on the network can claim it first.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

from flask import (
    Blueprint,
    Flask,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# Paths anyone may use without signing in: the Ollama-compatible API, health, and assets.
OPEN_PATHS = {"/api/chat", "/api/generate", "/api/tags", "/api/show", "/api/version", "/api/health"}
OPEN_PREFIXES = ("/static/", "/login", "/favicon.ico")

MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
MIN_PASSWORD_LENGTH = 8


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters")
    return generate_password_hash(password)


def load_secret_key(data_dir: Path) -> bytes:
    """The key that signs session cookies, created once and kept private to this user."""
    path = data_dir / "secret_key"
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        path.chmod(0o600)
    return path.read_bytes()


class LoginLimiter:
    """Slows down password guessing: after 5 failures, an address waits a minute."""

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked_for(self, address: str) -> int:
        with self._lock:
            recent = [
                t for t in self._failures.get(address, []) if time.time() - t < LOCKOUT_SECONDS
            ]
            self._failures[address] = recent
            if len(recent) < MAX_FAILURES:
                return 0
            return int(LOCKOUT_SECONDS - (time.time() - recent[0])) + 1

    def failed(self, address: str) -> None:
        with self._lock:
            self._failures.setdefault(address, []).append(time.time())

    def succeeded(self, address: str) -> None:
        with self._lock:
            self._failures.pop(address, None)


def _password_hash() -> str:
    settings = current_app.extensions["hooty"].settings
    settings.reload_if_changed()  # a password set with `hooty-ai password` works immediately
    return settings.get("auth", "password_hash")


def _fingerprint(password_hash: str) -> str:
    """Tied to the current password, so changing it signs everyone out."""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def is_signed_in() -> bool:
    current = _password_hash()
    return bool(current) and hmac.compare_digest(session.get("auth", ""), _fingerprint(current))


def init_auth(app: Flask, data_dir: Path, session_days: int) -> None:
    app.secret_key = load_secret_key(data_dir)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",  # cookies aren't sent on cross-site form posts
        PERMANENT_SESSION_LIFETIME=timedelta(days=session_days),
    )
    app.extensions["hooty_login_limiter"] = LoginLimiter()
    app.before_request(_require_login)
    app.register_blueprint(auth)


def _require_login():
    path = request.path
    if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES) or is_signed_in():
        return None
    if path.startswith(("/api/", "/chat/api/", "/code/api/")):
        message = (
            "Sign in first" if _password_hash() else "Set a password first: run `hooty-ai password`"
        )
        return jsonify({"error": message}), 401
    return redirect(url_for("auth.login", next=path))


auth = Blueprint("auth", __name__)


@auth.route("/login", methods=["GET", "POST"])
def login():
    if not _password_hash():
        return render_template("login.html", needs_setup=True), 503
    next_path = request.values.get("next", "/")
    if not next_path.startswith("/") or next_path.startswith("//"):
        next_path = "/"  # only redirect within Hooty
    error = None
    if request.method == "POST":
        limiter: LoginLimiter = current_app.extensions["hooty_login_limiter"]
        address = request.remote_addr or "unknown"
        wait = limiter.blocked_for(address)
        if wait:
            error = f"Too many attempts. Try again in {wait} seconds."
        elif check_password_hash(_password_hash(), request.form.get("password", "")):
            limiter.succeeded(address)
            session.clear()
            session.permanent = True
            session["auth"] = _fingerprint(_password_hash())
            return redirect(next_path)
        else:
            limiter.failed(address)
            error = "Wrong password."
    return render_template("login.html", error=error, next=next_path), 401 if error else 200


@auth.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
