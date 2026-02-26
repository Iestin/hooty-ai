"""Ollama API client with tool-calling loop for Cove Chat."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from typing import Generator

from config import OLLAMA_BASE, MAX_TOOL_ROUNDS, SYSTEM_PROMPT_TEMPLATE
from tools import get_tool_definitions, execute_tool


def _build_system_prompt(memory_context: str = "") -> str:
    """Build the system prompt with current date and optional memory context."""
    now = datetime.now()
    mem_block = ""
    if memory_context:
        mem_block = (
            f"\nYou remember these things about the user from previous conversations:\n"
            f"{memory_context}\n\n"
        )
    return SYSTEM_PROMPT_TEMPLATE.format(
        date=now.strftime("%B %d, %Y"),
        day_of_week=now.strftime("%A"),
        memory_context=mem_block,
    )


def _ollama_chat(model: str, messages: list[dict], tools: list[dict] | None = None,
                 stream: bool = False) -> urllib.request.Request:
    """Build and return an Ollama /api/chat request."""
    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": stream,
    }
    if tools:
        payload["tools"] = tools

    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{OLLAMA_BASE}/api/chat",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return req


def _call_ollama_no_stream(model: str, messages: list[dict],
                           tools: list[dict] | None = None) -> dict:
    """Make a non-streaming call to Ollama and return the response."""
    req = _ollama_chat(model, messages, tools=tools, stream=False)
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def _stream_ollama(model: str, messages: list[dict]) -> Generator[dict, None, None]:
    """Stream tokens from Ollama (no tools, final text generation)."""
    req = _ollama_chat(model, messages, stream=True)
    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def chat_with_tools(model: str, messages: list[dict],
                    tools_enabled: bool = True,
                    memory_context: str = "") -> Generator[str, None, str]:
    """
    Main entry point: agentic tool-calling loop with streaming response.

    Yields SSE-formatted strings:
      data: {"tool_call": {"name": "...", "args": {...}}}
      data: {"tool_result": {"name": "...", "result": "..."}}
      data: {"token": "..."}
      data: {"done": true}

    Returns the full assistant text response.
    """
    # Prepend system message
    system_msg = {"role": "system", "content": _build_system_prompt(memory_context)}
    full_messages = [system_msg] + messages

    tool_defs = get_tool_definitions() if tools_enabled else None

    # Tool-calling loop
    for _round in range(MAX_TOOL_ROUNDS):
        if not tools_enabled or not tool_defs:
            break

        # Non-streaming call to check for tool calls
        try:
            response = _call_ollama_no_stream(model, full_messages, tools=tool_defs)
        except Exception as e:
            err = f"[Ollama error: {e}]"
            yield f"data: {json.dumps({'token': err})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
            return err

        msg = response.get("message", {})
        tool_calls = msg.get("tool_calls")

        if not tool_calls:
            # No tool calls — model wants to respond with text
            # Append any content it produced and break to streaming
            if msg.get("content"):
                # Model gave a text response in non-streaming mode
                # We'll re-do this as streaming for better UX
                pass
            break

        # Process tool calls
        # First, add the assistant message with tool calls to the conversation
        full_messages.append(msg)

        for tc in tool_calls:
            func = tc.get("function", {})
            tool_name = func.get("name", "unknown")
            tool_args = func.get("arguments", {})

            # Notify frontend
            yield f"data: {json.dumps({'tool_call': {'name': tool_name, 'args': tool_args}})}\n\n"

            # Execute tool
            result = execute_tool(tool_name, tool_args)

            # Notify frontend of result
            summary = result[:200] + "..." if len(result) > 200 else result
            yield f"data: {json.dumps({'tool_result': {'name': tool_name, 'result': summary}})}\n\n"

            # Add tool result to conversation
            full_messages.append({
                "role": "tool",
                "content": result,
            })
    else:
        # Hit max rounds — force a text response by removing tools
        tool_defs = None

    # Final streaming response (no tools, just text generation)
    tokens: list[str] = []
    try:
        for chunk in _stream_ollama(model, full_messages):
            token = chunk.get("message", {}).get("content", "")
            if token:
                tokens.append(token)
                yield f"data: {json.dumps({'token': token})}\n\n"
            if chunk.get("done"):
                break
    except Exception as e:
        err = f"[Ollama error: {e}]"
        tokens.append(err)
        yield f"data: {json.dumps({'token': err})}\n\n"

    assistant_text = "".join(tokens)
    yield f"data: {json.dumps({'done': True})}\n\n"
    return assistant_text


def generate_title(model: str, user_message: str, assistant_response: str) -> str | None:
    """Ask the model to generate a short chat title. Returns None on failure."""
    try:
        messages = [
            {"role": "system", "content": "Generate a concise 5-8 word title for this conversation. Reply with ONLY the title, no quotes or punctuation."},
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": assistant_response[:500]},
            {"role": "user", "content": "Generate a title for this conversation."},
        ]
        response = _call_ollama_no_stream(model, messages)
        title = response.get("message", {}).get("content", "").strip()
        # Clean up: remove quotes, limit length
        title = title.strip('"\'').strip()
        if title and len(title) < 100:
            return title
    except Exception:
        pass
    return None
