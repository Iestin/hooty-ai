"""An in-memory fake of the Ollama HTTP API, plugged into httpx with MockTransport."""

from __future__ import annotations

import json

import httpx

MODELS = {
    "qwen3:8b": {"capabilities": ["completion", "tools", "thinking"], "ctx": 40960},
    "gemma3:12b": {"capabilities": ["completion", "vision"], "ctx": 131072},
    "qwen2.5-coder:14b": {"capabilities": ["completion", "tools"], "ctx": 32768},
}


class FakeOllama:
    """Records every request. Chat replies are scripted: each is a list of stream chunks."""

    def __init__(self, models: dict | None = None):
        self.models = dict(MODELS if models is None else models)
        self.requests: list[tuple[str, dict]] = []
        self.chat_replies: list[list[dict]] = []
        self.down = False
        self.version = "0.16.2"

    # Scripting helpers
    def reply_text(self, *pieces: str) -> None:
        chunks = [{"message": {"role": "assistant", "content": p}, "done": False} for p in pieces]
        chunks.append({"message": {"role": "assistant", "content": ""}, "done": True})
        self.chat_replies.append(chunks)

    def reply_tool_call(self, name: str, arguments: dict) -> None:
        call = {"function": {"name": name, "arguments": arguments}}
        self.chat_replies.append(
            [
                {"message": {"role": "assistant", "content": "", "tool_calls": [call]}},
                {"message": {"role": "assistant", "content": ""}, "done": True},
            ]
        )

    def chat_requests(self) -> list[dict]:
        return [body for path, body in self.requests if path == "/api/chat"]

    # Transport
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        self.requests.append((path, body))

        if path == "/api/tags":
            return httpx.Response(200, json={"models": [self._tag(n) for n in self.models]})
        if path == "/api/show":
            model = self.models.get(body.get("model"))
            if model is None:
                return httpx.Response(404, json={"error": "model not found"})
            info = {"general.architecture": "x", "x.context_length": model["ctx"]}
            return httpx.Response(
                200, json={"capabilities": model["capabilities"], "model_info": info}
            )
        if path == "/api/version":
            return httpx.Response(200, json={"version": self.version})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if path == "/api/delete":
            self.models.pop(body.get("model"), None)
            return httpx.Response(200)
        if path in ("/api/chat", "/api/generate"):
            if not self.chat_replies:
                return httpx.Response(500, json={"error": "no scripted reply"})
            lines = "".join(json.dumps(c) + "\n" for c in self.chat_replies.pop(0))
            return httpx.Response(200, content=lines.encode())
        return httpx.Response(404, json={"error": f"unknown path {path}"})

    @staticmethod
    def _tag(name: str) -> dict:
        return {"name": name, "size": 5 * 1024**3, "details": {"family": name.split(":")[0]}}
