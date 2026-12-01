"""The chat pipeline: system prompt, model defaults, tools, and streaming back to the client.

Every request is streamed from Ollama, even when the client asked for a single JSON
reply. That keeps one code path: chunks are either forwarded as they arrive
(``stream: true``) or merged into one response at the end (``stream: false``).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

from flask import Response

from . import enhance
from .ollama import OllamaClient, OllamaError
from .prompts import build_system_prompt, with_system_prompt
from .registry import ModelRegistry
from .settings import Settings
from .tools import ToolBox

log = logging.getLogger(__name__)

PROXY_HEADER = {"X-Hooty-AI": "proxied"}
MIN_CONTEXT_CHARS = 2000
MAX_CONTEXT_CHARS = 12000


class ChatRequestError(Exception):
    """A chat request that can't be served (reported before any streaming starts)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def error_response(message: str, status: int = 400) -> Response:
    return Response(json.dumps({"error": message}), status=status, mimetype="application/json")


class ChatService:
    def __init__(
        self,
        settings: Settings,
        client: OllamaClient,
        registry: ModelRegistry,
        toolbox: ToolBox,
    ):
        self.settings = settings
        self.client = client
        self.registry = registry
        self.toolbox = toolbox

    # ── /api/chat ─────────────────────────────────────────────────────

    def chat(self, body: dict) -> Response:
        try:
            chunks = self.stream(body)
        except ChatRequestError as e:
            return error_response(e.message, e.status)
        return self._respond(chunks, stream=body.get("stream", True))

    def stream(
        self,
        body: dict,
        events: bool = False,
        use_tools: bool = True,
        toolbox: ToolBox | None = None,
        system_extra: str = "",
    ) -> Iterator[dict]:
        """Validate a chat request and return its stream of Ollama chunks.

        Raises ChatRequestError right away for bad requests. With ``events=True``, the
        stream also carries ``{"hooty_event": {...}}`` items announcing tool calls and
        results, for Hooty's own Chat app; Ollama API clients never see them.
        ``use_tools=False`` turns tools and context injection off for this request.
        ``toolbox`` replaces the tools offered to tool-calling models for this one request
        (Code's project chats pass one with the project tools added), and
        ``system_extra`` is added to the system prompt.
        """
        toolbox = toolbox or self.toolbox
        messages = body.get("messages")
        if not isinstance(messages, list):
            raise ChatRequestError("'messages' must be a list")
        model = body.get("model", "")
        profile = self.registry.get(model) if model else None
        capabilities = profile["capabilities"] if profile else []

        if profile and _has_images(messages) and "vision" not in capabilities:
            vision = ", ".join(self.registry.with_capability("vision")) or "none installed"
            raise ChatRequestError(
                f"Model '{model}' does not support images. Vision models: {vision}"
            )

        tools_on = use_tools and self.settings.get("tools", "enabled")
        # If the client sent its own tools, it runs them itself: pass them through untouched.
        client_has_tools = bool(body.get("tools"))
        use_our_tools = tools_on and not client_has_tools and "tool_calling" in capabilities

        extra = ""
        if tools_on and not client_has_tools and not use_our_tools:
            extra = enhance.build_context(
                self.toolbox,  # injected context always uses the normal tools
                _last_user_text(messages),
                auto_search=self.settings.get("search", "enabled")
                and self.settings.get("search", "auto_search"),
                max_chars=self._context_budget(body, profile),
            )

        if system_extra:
            extra = f"{system_extra}\n\n{extra}" if extra else system_extra
        request = dict(body)
        request["messages"] = with_system_prompt(
            messages, build_system_prompt(self.settings, extra)
        )
        request = _apply_model_defaults(request, profile)

        if use_our_tools:
            return self._tool_rounds(request, events, toolbox)
        return self.client.stream_json("/api/chat", request)

    def _tool_rounds(
        self, request: dict, events: bool = False, toolbox: ToolBox | None = None
    ) -> Iterator[dict]:
        """Let the model call tools, streaming its text to the client as it goes.

        Each round streams one model reply. Text is forwarded immediately. If the reply
        ends with tool calls, we run them, add the results, and start another round.
        The last allowed round offers no tools, so the model must answer in text.
        """
        toolbox = toolbox or self.toolbox
        messages = list(request["messages"])
        max_rounds = int(self.settings.get("tools", "max_rounds"))
        seen_calls: set[str] = set()
        force_answer = False

        for round_number in range(max_rounds + 1):
            offer_tools = not force_answer and round_number < max_rounds
            round_request = {**request, "messages": messages}
            if offer_tools:
                round_request["tools"] = toolbox.definitions()

            text, tool_calls = "", []
            for chunk in self.client.stream_json("/api/chat", round_request):
                message = chunk.get("message", {})
                if message.get("tool_calls"):
                    tool_calls.extend(message["tool_calls"])
                    continue
                text += message.get("content", "")
                if chunk.get("done") and tool_calls:
                    continue  # not the end of the conversation yet
                yield chunk

            if not tool_calls:
                return

            messages.append({"role": "assistant", "content": text, "tool_calls": tool_calls})
            for call in tool_calls:
                function = call.get("function", {})
                name, args = function.get("name", ""), function.get("arguments", {})
                signature = json.dumps([name, args], sort_keys=True)
                if signature in seen_calls:
                    log.warning("Repeated tool call %s; asking the model to answer", name)
                    result = "You already ran this exact call. Answer using the results above."
                    force_answer = True
                else:
                    seen_calls.add(signature)
                    if events:
                        yield {"hooty_event": {"tool_call": {"name": name, "args": args}}}
                    result = toolbox.run(name, args)
                    if events:
                        yield {"hooty_event": {"tool_result": {"name": name, "result": result}}}
                messages.append({"role": "tool", "tool_name": name, "content": result})

    # ── /api/generate ─────────────────────────────────────────────────

    def generate(self, body: dict) -> Response:
        profile = self.registry.get(body.get("model", "")) if body.get("model") else None
        request = _apply_model_defaults(dict(body), profile)
        system_prompt = build_system_prompt(self.settings)
        if request.get("system"):
            system_prompt = f"{system_prompt}\n\n{request['system']}"
        request["system"] = system_prompt
        chunks = self.client.stream_json("/api/generate", request)
        return self._respond(chunks, stream=body.get("stream", True))

    # ── Helpers ───────────────────────────────────────────────────────

    def _context_budget(self, body: dict, profile: dict | None) -> int:
        """How many characters of injected context fit: ~25% of the context window.

        A token is ~4 characters, so 25% of N tokens is ~N characters.
        """
        parameters = (profile or {}).get("parameters", {})
        num_ctx = (
            (body.get("options") or {}).get("num_ctx")
            or parameters.get("num_ctx")
            or self.settings.get("context", "default_num_ctx")
        )
        if profile and profile.get("context_length"):
            num_ctx = min(num_ctx, profile["context_length"])
        return max(MIN_CONTEXT_CHARS, min(int(num_ctx), MAX_CONTEXT_CHARS))

    @staticmethod
    def _respond(chunks: Iterator[dict], stream: bool) -> Response:
        # Pull the first chunk now, so connection errors become a proper HTTP error
        # instead of a broken stream.
        try:
            first = next(chunks, None)
        except OllamaError as e:
            return error_response(e.message, e.status)

        if not stream:
            collected = [first] if first else []
            try:
                collected.extend(chunks)
            except OllamaError as e:
                return error_response(e.message, e.status)
            return Response(
                json.dumps(merge_chunks(collected)),
                mimetype="application/json",
                headers=PROXY_HEADER,
            )

        def lines() -> Iterator[str]:
            if first:
                yield json.dumps(first) + "\n"
            try:
                for chunk in chunks:
                    yield json.dumps(chunk) + "\n"
            except OllamaError as e:
                yield json.dumps({"error": e.message}) + "\n"

        return Response(lines(), mimetype="application/x-ndjson", headers=PROXY_HEADER)


def merge_chunks(chunks: list[dict]) -> dict:
    """Combine streamed chunks into the single reply Ollama gives when stream is false."""
    if not chunks:
        return {}
    final = dict(chunks[-1])
    if any("response" in c for c in chunks):  # /api/generate
        final["response"] = "".join(c.get("response", "") for c in chunks)
        return final
    message = {"role": "assistant", "content": ""}
    thinking, tool_calls = "", []
    for chunk in chunks:
        part = chunk.get("message", {})
        message["content"] += part.get("content", "")
        thinking += part.get("thinking", "")
        tool_calls.extend(part.get("tool_calls", []))
    if thinking:
        message["thinking"] = thinking
    if tool_calls:
        message["tool_calls"] = tool_calls
    final["message"] = message
    return final


def _apply_model_defaults(request: dict, profile: dict | None) -> dict:
    """Fill in the model's saved default options (e.g. temperature) the client didn't set."""
    defaults = (profile or {}).get("parameters") or {}
    if not defaults:
        return request
    options = dict(request.get("options") or {})
    for key, value in defaults.items():
        options.setdefault(key, value)
    return {**request, "options": options}


def _has_images(messages: list[dict]) -> bool:
    return any(isinstance(m, dict) and m.get("images") for m in messages)


def _last_user_text(messages: list[dict]) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content", "")
            return content if isinstance(content, str) else ""
    return ""
