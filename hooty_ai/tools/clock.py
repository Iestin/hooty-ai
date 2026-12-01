"""Date and time."""

from __future__ import annotations

import json

from ..prompts import now
from .base import ToolContext, tool


@tool("Get the current date, time, and timezone.")
def get_current_datetime(ctx: ToolContext) -> str:
    current = now(ctx.settings)
    return json.dumps(
        {
            "date": current.strftime("%Y-%m-%d"),
            "time": current.strftime("%H:%M:%S"),
            "day_of_week": current.strftime("%A"),
            "timezone": str(current.tzinfo),
            "iso": current.isoformat(),
        }
    )
