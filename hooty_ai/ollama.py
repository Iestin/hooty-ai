"""A small HTTP client for the Ollama API, shared by the whole app."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx

log = logging.getLogger(__name__)


class OllamaError(Exception):
    """An Ollama request failed. ``status`` is the HTTP status to report to our client."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status


class OllamaClient:
    def __init__(self, base_url: str, timeout: float = 300, transport=None):
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=5),
            transport=transport,
        )

    # ── Low-level ─────────────────────────────────────────────────────

    def request_json(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = self._http.request(method, path, json=body)
        except httpx.RequestError as e:
            raise OllamaError(f"Cannot reach Ollama at {self.base_url}: {e}") from e
        _raise_for_status(response)
        try:
            return response.json() if response.content else {}
        except ValueError as e:
            raise OllamaError(f"Ollama sent invalid JSON for {path}") from e

    def open_stream(self, method: str, path: str, body: dict | None = None) -> httpx.Response:
        """Start a streaming request. Errors are raised now, before any bytes are sent on.

        The caller must close the returned response (iterating it to the end does).
        """
        request = self._http.build_request(method, path, json=body)
        try:
            response = self._http.send(request, stream=True)
        except httpx.RequestError as e:
            raise OllamaError(f"Cannot reach Ollama at {self.base_url}: {e}") from e
        if response.is_error:
            response.read()
            response.close()
            _raise_for_status(response)
        return response

    def stream_json(self, path: str, body: dict) -> Iterator[dict]:
        """POST with streaming on and yield each NDJSON line as a dict."""
        response = self.open_stream("POST", path, {**body, "stream": True})
        try:
            for line in response.iter_lines():
                if line.strip():
                    yield json.loads(line)
        except httpx.HTTPError as e:
            raise OllamaError(f"Ollama stream interrupted: {e}") from e
        finally:
            response.close()

    # ── Endpoints ─────────────────────────────────────────────────────

    def tags(self) -> list[dict]:
        return self.request_json("GET", "/api/tags").get("models", [])

    def running(self) -> list[dict]:
        return self.request_json("GET", "/api/ps").get("models", [])

    def show(self, name: str) -> dict:
        return self.request_json("POST", "/api/show", {"model": name})

    def delete(self, name: str) -> None:
        self.request_json("DELETE", "/api/delete", {"model": name})


def _raise_for_status(response: httpx.Response) -> None:
    if not response.is_error:
        return
    try:
        message: Any = response.json().get("error", response.text)
    except ValueError:
        message = response.text
    raise OllamaError(str(message), status=response.status_code)
