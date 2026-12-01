"""Pick a model for a task: detect the task type, then use the routing table."""

from __future__ import annotations

import re

from .registry import ModelRegistry
from .settings import Settings

_CODING = re.compile(
    r"\b(code|function|implement|refactor|debug|bugs?|syntax|compile|class|method|api|"
    r"endpoint|script|program|algorithm|traceback|stack ?trace|exception|regex|sql|"
    r"python|javascript|typescript|rust|golang|java|html|css)\b",
    re.IGNORECASE,
)
_VISION = re.compile(
    r"\b(image|photo|picture|screenshot|diagram|chart|visual|look at|see this)\b", re.IGNORECASE
)
_REASONING = re.compile(
    r"\b(reason|analy[sz]e|think step|compare|evaluate|pros and cons|why does|explain why|"
    r"logic|proof|mathematical)\b",
    re.IGNORECASE,
)


def detect_task_type(message: str, has_images: bool = False) -> str:
    if has_images:
        return "vision"
    if _CODING.search(message):
        return "coding"
    if _REASONING.search(message):
        return "reasoning"
    if _VISION.search(message):
        return "vision"
    return "chat"


def route(
    settings: Settings,
    registry: ModelRegistry,
    task_type: str | None = None,
    message: str = "",
    has_images: bool = False,
) -> dict:
    """Return {"model", "task_type", "auto_detected"} for a request."""
    auto = task_type is None
    task_type = task_type or detect_task_type(message, has_images)
    table = settings.get("routing")
    installed = registry.all()

    model = table.get(task_type) or table.get("default", "")
    if model not in installed:
        model = table.get("default", "")
    # Images need a vision model even if the routing table says otherwise.
    if task_type == "vision" and "vision" not in installed.get(model, {}).get("capabilities", []):
        vision_models = registry.with_capability("vision")
        model = vision_models[0] if vision_models else model
    return {"model": model, "task_type": task_type, "auto_detected": auto}
