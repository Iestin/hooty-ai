"""Smart model routing — pick the best model for a task type."""

from __future__ import annotations

import re

import models
import rules

# Keywords that hint at task type (used for auto-detection)
_CODING_PATTERNS = re.compile(
    r"\b(code|function|implement|refactor|debug|bugs?|syntax|compile|"
    r"class|method|api|endpoint|script|program|algorithm|"
    r"traceback|stack ?trace|exception|regex|sql|"
    r"python|javascript|typescript|rust|golang|java|html|css)\b",
    re.IGNORECASE,
)
_VISION_PATTERNS = re.compile(
    r"\b(image|photo|picture|screenshot|diagram|chart|visual|look at|see this)\b",
    re.IGNORECASE,
)
_REASONING_PATTERNS = re.compile(
    r"\b(reason|analyze|think step|compare|evaluate|pros and cons|"
    r"why does|explain why|logic|proof|mathematical)\b",
    re.IGNORECASE,
)


def detect_task_type(message: str, has_images: bool = False) -> str:
    """Auto-detect task type from message content."""
    if has_images:
        return "vision"
    if _CODING_PATTERNS.search(message):
        return "coding"
    if _REASONING_PATTERNS.search(message):
        return "reasoning"
    if _VISION_PATTERNS.search(message):
        return "vision"
    return "chat"


def route(task_type: str | None = None, message: str = "", has_images: bool = False) -> dict:
    """
    Return the best model for a task.

    Args:
        task_type: Explicit task type (coding, chat, vision, reasoning).
                   If None, auto-detected from message.
        message: User message for auto-detection.
        has_images: Whether the request includes images.

    Returns:
        {"model": "<name>", "task_type": "<type>", "auto_detected": bool}
    """
    auto = task_type is None
    if auto:
        task_type = detect_task_type(message, has_images)

    routing_table = rules.get_routing()
    model = routing_table.get(task_type, routing_table.get("default", ""))

    # Verify the routed model actually exists
    if model and models.get(model) is None:
        # Fall back to default
        model = routing_table.get("default", "")

    return {
        "model": model,
        "task_type": task_type,
        "auto_detected": auto,
    }
