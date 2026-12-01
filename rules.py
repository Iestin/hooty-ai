"""Rules engine — load rules.yaml, build system prompts, user preferences."""
from __future__ import annotations

import logging
from datetime import datetime

import yaml

from config import RULES_YAML

log = logging.getLogger(__name__)

_rules: dict = {}


def load() -> dict:
    """Load rules from rules.yaml."""
    global _rules
    if not RULES_YAML.exists():
        _rules = _defaults()
        save(_rules)
        return _rules
    try:
        _rules = yaml.safe_load(RULES_YAML.read_text()) or _defaults()
    except (yaml.YAMLError, OSError) as e:
        log.warning("Failed to load rules.yaml: %s", e)
        _rules = _defaults()
    return _rules


def save(rules: dict) -> None:
    """Write rules back to rules.yaml."""
    global _rules
    RULES_YAML.parent.mkdir(parents=True, exist_ok=True)
    RULES_YAML.write_text(yaml.dump(rules, default_flow_style=False, sort_keys=False))
    _rules = rules


def get() -> dict:
    """Return current rules."""
    return _rules


def _defaults() -> dict:
    return {
        "user": {"name": "", "timezone": "America/Toronto"},
        "system_instructions": (
            "You are a helpful AI assistant running locally.\n"
            "Be concise and direct. Cite sources when using search results.\n"
            "Today is {date} ({day_of_week}).\n"
        ),
        "routing": {
            "default": "qwen3:8b",
            "coding": "qwen2.5-coder:14b",
            "vision": "qwen2.5vl:7b",
            "reasoning": "cogito:8b",
        },
        "capability_defaults": {
            "tool_calling": ["qwen3"],
            "thinking": ["qwen3"],
            "vision": ["qwen2.5vl"],
        },        "python": {"enabled": False},
    }


def build_system_prompt(extra: str = "") -> str:
    """Build the system prompt with date/day placeholders filled in."""
    now = datetime.now()
    template = _rules.get("system_instructions", "")
    # str.replace, not str.format: user prompts may contain other braces (e.g. JSON).
    prompt = (
        template.replace("{date}", now.strftime("%Y-%m-%d"))
        .replace("{day_of_week}", now.strftime("%A"))
    )

    user_name = _rules.get("user", {}).get("name", "")
    if user_name:
        prompt += f"\nThe user's name is {user_name}.\n"

    if extra:
        prompt += f"\n{extra}"

    return prompt.strip()


def get_routing() -> dict:
    """Return the routing table (task_type -> model_name)."""
    return _rules.get("routing", {})
