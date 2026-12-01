"""Ollama proxy — forward requests with system prompt injection, web search, and tool calling."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

from flask import Response

import models
import rules
import tools
from config import MAX_TOOL_ROUNDS, OLLAMA_BASE, OLLAMA_TIMEOUT

log = logging.getLogger(__name__)


# ── System prompt helpers ─────────────────────────────────────────


def _inject_system_prompt(messages: list[dict], extra: str = "") -> list[dict]:
    """Prepend/replace the system message with hooty-ai's global system prompt."""
    system_prompt = rules.build_system_prompt(extra=extra)
    if not system_prompt:
        return messages

    if messages and messages[0].get("role") == "system":
        existing = messages[0]["content"]
        messages = list(messages)
        messages[0] = {
            "role": "system",
            "content": f"{system_prompt}\n\n{existing}",
        }
    else:
        messages = [{"role": "system", "content": system_prompt}, *list(messages)]

    return messages


def _apply_model_defaults(body: dict) -> dict:
    """Apply model-specific parameter defaults (temperature, etc.)."""
    model_name = body.get("model", "")
    defaults = models.get_parameters(model_name)
    if not defaults:
        return body

    options = body.get("options", {})
    for key, value in defaults.items():
        if key not in options and key not in body:
            options[key] = value

    if options:
        body = dict(body)
        body["options"] = options
    return body


def _validate_capability(model_name: str, messages: list[dict]) -> str | None:
    """Check if the model can handle this request. Returns error message or None."""
    profile = models.get(model_name)
    if not profile:
        return None

    capabilities = profile.get("capabilities", [])

    for msg in messages:
        has_images = isinstance(msg.get("images"), list) and msg["images"]
        if has_images and "vision" not in capabilities:
            return (
                f"Model '{model_name}' does not support vision. "
                f"Try a vision-capable model like: "
                f"{', '.join(models.get_by_capability('vision')) or 'none available'}"
            )
    return None


def _get_last_user_message(messages: list[dict]) -> str:
    """Extract the text of the last user message."""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content
    return ""


def _is_search_enabled() -> bool:
    """Check if search is enabled in rules."""
    cfg = rules.get()
    search_cfg = cfg.get("search", {})
    return search_cfg.get("enabled", True)


# ── Tool-calling loop (for models with tool_calling capability) ───


def _tool_calling_loop(body: dict) -> Response:
    """
    Non-streaming tool loop for tool-calling models.
    1. Send request with tool definitions
    2. If model returns tool_calls → execute them, add results, repeat
    3. After final text response (or max rounds), stream it back
    """
    model_name = body.get("model", "")
    messages = body.get("messages", [])

    # Inject system prompt and tool defs
    messages = _inject_system_prompt(messages)
    body["messages"] = messages
    tool_defs = tools.get_tool_defs()
    body["tools"] = tool_defs
    body = _apply_model_defaults(body)

    # Track calls to detect duplicate loops
    tool_names = {t["function"]["name"] for t in tool_defs}
    previous_calls: list[str] = []  # serialized call signatures

    # Tool loop: non-streaming calls to detect tool_calls
    for round_num in range(MAX_TOOL_ROUNDS):
        loop_body = dict(body)
        loop_body["stream"] = False

        log.info("Tool loop round %d for %s", round_num + 1, model_name)

        try:
            result = _call_ollama_json("/api/chat", loop_body)
        except OllamaError as e:
            return e.to_response()

        assistant_msg = result.get("message", {})
        tool_calls_list = assistant_msg.get("tool_calls")

        if not tool_calls_list:
            # No tool calls — model gave a text response
            body["messages"].append(assistant_msg)
            resp_data = json.dumps(result).encode()
            return Response(
                resp_data,
                content_type="application/json",
                headers={"X-Hooty-AI": "proxied"},
            )

        # Model wants to call tools — execute them
        body["messages"].append(assistant_msg)

        for tc in tool_calls_list:
            fn = tc.get("function", {})
            tool_name = fn.get("name", "")
            tool_args = fn.get("arguments", {})

            # Detect duplicate calls (same tool + same args in a row)
            call_sig = json.dumps({"name": tool_name, "args": tool_args}, sort_keys=True)
            if call_sig in previous_calls:
                log.warning("Duplicate tool call detected: %s — breaking loop", tool_name)
                body.pop("tools", None)
                break
            previous_calls.append(call_sig)

            # Validate tool name exists
            if tool_name not in tool_names:
                log.warning("Hallucinated tool: %s", tool_name)
                body["messages"].append(
                    {
                        "role": "tool",
                        "content": f"Error: tool '{tool_name}' does not exist. "
                        f"Available tools: {', '.join(sorted(tool_names))}",
                    }
                )
                continue

            log.info("Executing tool: %s(%s)", tool_name, json.dumps(tool_args))
            tool_result = tools.execute_tool(tool_name, tool_args)

            body["messages"].append(
                {
                    "role": "tool",
                    "content": tool_result,
                }
            )

    # Max rounds exhausted — do a final streaming call without tools
    log.info("Tool loop max rounds reached, final call for %s", model_name)
    body.pop("tools", None)
    final_body = dict(body)
    final_body["stream"] = body.get("_original_stream", True)
    return _forward_to_ollama("/api/chat", final_body, final_body.get("stream", True))


# ── Auto-enhance (for non-tool-calling models) ───────────────────


def _auto_enhance(body: dict) -> Response:
    """
    For models without tool_calling: analyze the user message,
    proactively run tools if needed, inject results into system prompt.
    """
    messages = body.get("messages", [])
    stream = body.get("stream", True)
    user_msg = _get_last_user_message(messages)

    extra_context_parts = []

    # Always inject current datetime for context
    datetime_info = tools.get_current_datetime()
    extra_context_parts.append(f"Current date/time information: {datetime_info}")

    # Inject stored memories if any exist
    memories = tools.memory_get_all()
    if memories:
        mem_lines = ["Things you remember about the user:"]
        for mem in memories:
            mem_lines.append(f"- {mem['key']}: {mem['value']}")
        extra_context_parts.append("\n".join(mem_lines))

    search_cfg = rules.get().get("search", {})
    auto_search = search_cfg.get("auto_search", True)

    # Auto web search (3 results to save context space)
    if auto_search and user_msg and tools.needs_search(user_msg):
        log.info("Auto-search triggered for: %s", user_msg[:80])
        search_results = tools.web_search(user_msg, num_results=3)
        extra_context_parts.append(
            f"\n--- Web search results (use these to answer the user's question) ---\n"
            f"{search_results}\n"
            f"--- End search results ---"
        )

    # Auto calculate
    if user_msg:
        expr = tools.needs_calculation(user_msg)
        if expr:
            log.info("Auto-calculate triggered: %s", expr)
            calc_result = tools.calculate(expr)
            extra_context_parts.append(
                f"\n--- Calculation result ---\n{calc_result}\n--- End calculation ---"
            )

    # Auto URL fetch
    if user_msg:
        urls = tools.extract_urls(user_msg)
        for url in urls[:2]:  # limit to first 2 URLs
            log.info("Auto-fetch URL: %s", url)
            page_content = tools.read_webpage(url, max_chars=2000)
            extra_context_parts.append(
                f"\n--- Webpage content ---\n{page_content}\n--- End webpage ---"
            )

    # Auto file read
    if user_msg:
        file_paths = tools.extract_file_paths(user_msg)
        for fp in file_paths[:3]:  # limit to first 3 paths
            log.info("Auto-read file: %s", fp)
            expanded = os.path.expanduser(fp)
            if os.path.isdir(expanded):
                file_content = tools.list_files(fp)
            else:
                file_content = tools.read_file(fp, max_chars=3000)
            extra_context_parts.append(f"\n--- Local file ---\n{file_content}\n--- End file ---")

    extra = "\n\n".join(extra_context_parts)

    # Cap injected context to avoid blowing the model's context window.
    # ~4 chars per token, leave room for system prompt + conversation.
    model_name = body.get("model", "")
    profile = models.get(model_name) or {}
    ctx_len = profile.get("context_length", 8192)
    # Use at most 25% of context window for injected content
    # (ctx_len tokens * 4 chars/token * 25% == ctx_len chars)
    max_inject_chars = ctx_len
    max_inject_chars = max(2000, min(max_inject_chars, 12000))
    if len(extra) > max_inject_chars:
        extra = extra[:max_inject_chars] + "\n\n[...context truncated to fit model window]"

    messages = _inject_system_prompt(messages, extra=extra)
    body["messages"] = messages
    body = _apply_model_defaults(body)

    return _forward_to_ollama("/api/chat", body, stream)


# ── Main proxy entry points ──────────────────────────────────────


def proxy_chat(body: dict) -> Response:
    """
    Proxy /api/chat to Ollama with enhancements:
    - Capability validation
    - Tool-calling loop (for tool_calling models)
    - Auto-search context injection (for all other models)
    - System prompt injection + parameter defaults
    """
    model_name = body.get("model", "")
    messages = body.get("messages", [])

    # Validate capability
    error = _validate_capability(model_name, messages)
    if error:
        error_body = json.dumps({"error": error})
        return Response(error_body, status=400, content_type="application/json")

    search_enabled = _is_search_enabled()

    if search_enabled and models.has_capability(model_name, "tool_calling"):
        # Strategy 1: Tool-calling loop
        body["_original_stream"] = body.get("stream", True)
        return _tool_calling_loop(body)
    elif search_enabled:
        # Strategy 2: Auto-enhance context injection
        return _auto_enhance(body)
    else:
        # Search disabled — plain passthrough
        messages = _inject_system_prompt(messages)
        body["messages"] = messages
        body = _apply_model_defaults(body)
        return _forward_to_ollama("/api/chat", body, body.get("stream", True))


def proxy_generate(body: dict) -> Response:
    """Proxy /api/generate to Ollama with parameter defaults."""
    body = _apply_model_defaults(body)
    stream = body.get("stream", True)

    system_prompt = rules.build_system_prompt()
    if system_prompt:
        existing_system = body.get("system", "")
        if existing_system:
            body["system"] = f"{system_prompt}\n\n{existing_system}"
        else:
            body["system"] = system_prompt

    return _forward_to_ollama("/api/generate", body, stream)


def proxy_tags() -> Response:
    """Proxy /api/tags for backward compatibility."""
    return _forward_to_ollama("/api/tags", None, stream=False, method="GET")


def proxy_show(body: dict) -> Response:
    """Proxy /api/show to Ollama (model info/existence check)."""
    return _forward_to_ollama("/api/show", body, stream=False)


def proxy_pull(body: dict) -> Response:
    """Proxy model pull to Ollama (streamed)."""
    return _forward_to_ollama("/api/pull", body, stream=True)


# ── Ollama communication ─────────────────────────────────────────


class OllamaError(Exception):
    """Wraps an error from Ollama into a Flask Response."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status
        self.message = message

    def to_response(self) -> Response:
        return Response(
            json.dumps({"error": self.message}),
            status=self.status,
            content_type="application/json",
        )


def _call_ollama_json(path: str, body: dict) -> dict:
    """Make a non-streaming JSON call to Ollama. Raises OllamaError on failure."""
    url = f"{OLLAMA_BASE}{path}"
    # Strip internal keys
    clean_body = {k: v for k, v in body.items() if not k.startswith("_")}
    req_data = json.dumps(clean_body).encode()
    req = urllib.request.Request(
        url,
        data=req_data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        resp = urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT)
        data = resp.read()
        resp.close()
        return json.loads(data)
    except urllib.error.HTTPError as e:
        error_body = e.read().decode() if e.fp else str(e)
        raise OllamaError(error_body, status=e.code) from e
    except urllib.error.URLError as e:
        raise OllamaError(f"Cannot reach Ollama: {e.reason}", status=502) from e
    except Exception as e:
        log.exception("Unexpected error calling Ollama %s", path)
        raise OllamaError(f"Proxy error: {e!s}", status=500) from e


def _forward_to_ollama(
    path: str,
    body: dict | None,
    stream: bool,
    method: str = "POST",
) -> Response:
    """Forward a request to Ollama and return the response."""
    url = f"{OLLAMA_BASE}{path}"

    try:
        if method == "GET":
            req = urllib.request.Request(url, method="GET")
        else:
            # Strip internal keys
            clean_body = {k: v for k, v in body.items() if not k.startswith("_")} if body else {}
            req_data = json.dumps(clean_body).encode() if body else b""
            req = urllib.request.Request(
                url,
                data=req_data,
                headers={"Content-Type": "application/json"},
                method=method,
            )

        resp = urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT)

        if stream and method == "POST":

            def generate():
                try:
                    while True:
                        chunk = resp.read(4096)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    resp.close()

            return Response(
                generate(),
                content_type=resp.headers.get("Content-Type", "application/x-ndjson"),
                headers={"X-Hooty-AI": "proxied"},
            )
        else:
            data = resp.read()
            resp.close()
            return Response(
                data,
                status=resp.status,
                content_type=resp.headers.get("Content-Type", "application/json"),
                headers={"X-Hooty-AI": "proxied"},
            )

    except urllib.error.HTTPError as e:
        error_body = e.read().decode() if e.fp else json.dumps({"error": str(e)})
        return Response(error_body, status=e.code, content_type="application/json")
    except urllib.error.URLError as e:
        error_body = json.dumps({"error": f"Cannot reach Ollama: {e.reason}"})
        return Response(error_body, status=502, content_type="application/json")
    except Exception as e:
        log.exception("Unexpected error forwarding to Ollama %s", path)
        error_body = json.dumps({"error": f"Proxy error: {e!s}"})
        return Response(error_body, status=500, content_type="application/json")
