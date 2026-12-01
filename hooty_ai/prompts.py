"""System prompt building and timezone-aware "now"."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .settings import Settings


def now(settings: Settings) -> datetime:
    """Current time in the user's configured timezone (or the machine's, if unset/invalid)."""
    tz_name = settings.get("user", "timezone")
    if tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.now().astimezone()


def build_system_prompt(settings: Settings, extra: str = "") -> str:
    current = now(settings)
    # str.replace, not str.format: user prompts may contain other braces (e.g. JSON).
    prompt = (
        settings.get("system_instructions")
        .replace("{date}", current.strftime("%Y-%m-%d"))
        .replace("{day_of_week}", current.strftime("%A"))
    )
    user_name = settings.get("user", "name")
    if user_name:
        prompt += f"\nThe user's name is {user_name}.\n"
    if extra:
        prompt += f"\n{extra}"
    return prompt.strip()


def with_system_prompt(messages: list[dict], system_prompt: str) -> list[dict]:
    """Return messages with our system prompt first, merged into any client system message."""
    if not system_prompt:
        return list(messages)
    if messages and messages[0].get("role") == "system":
        merged = {"role": "system", "content": f"{system_prompt}\n\n{messages[0]['content']}"}
        return [merged, *messages[1:]]
    return [{"role": "system", "content": system_prompt}, *messages]
