"""Current date/time tool."""
from __future__ import annotations

from datetime import datetime
import time

DATETIME_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "get_current_datetime",
        "description": "Get the current date, time, day of week, and timezone. Use when the user asks what time or date it is.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
}


def get_current_datetime() -> str:
    now = datetime.now()
    tz_name = time.tzname[time.daylight] if time.daylight else time.tzname[0]
    return (
        f"Current date and time: {now.strftime('%A, %B %d, %Y at %I:%M %p')} "
        f"({tz_name})"
    )
