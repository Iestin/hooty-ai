"""Cove Chat configuration — constants, paths, system prompt template."""
from __future__ import annotations

import os

OLLAMA_BASE = os.environ.get("OLLAMA_BASE", "http://localhost:11434")
CHATS_DIR = os.path.expanduser("~/cove-chat/chats")
MEMORY_DB = os.path.expanduser("~/cove-chat/memory.db")
KNOWLEDGE_DIR = os.path.expanduser("~/cove-chat/knowledge")
KNOWLEDGE_DB = os.path.expanduser("~/cove-chat/knowledge.db")

# Brave Search API key (free tier: 2000 queries/month)
# Set via environment variable or place in ~/cove-chat/brave_api_key.txt
BRAVE_API_KEY = os.environ.get("BRAVE_API_KEY", "")
if not BRAVE_API_KEY:
    _key_file = os.path.expanduser("~/cove-chat/brave_api_key.txt")
    if os.path.exists(_key_file):
        with open(_key_file) as f:
            BRAVE_API_KEY = f.read().strip()

# Tool-calling loop cap
MAX_TOOL_ROUNDS = 5

# Python execution limits
PYTHON_TIMEOUT = 10  # seconds
PYTHON_OUTPUT_CAP = 5120  # bytes

SYSTEM_PROMPT_TEMPLATE = """\
You are a helpful AI assistant running locally via Ollama. Today is {date} ({day_of_week}).

You have access to the following tools. Use them when appropriate:
- **web_search**: Search the web for current information. Use this for questions about recent events, facts you're unsure about, or anything that benefits from up-to-date information. Cite sources when using search results.
- **calculate**: Evaluate mathematical expressions safely. Use for any arithmetic, unit conversions, or calculations.
- **get_current_datetime**: Get the current date, time, and timezone. Use when asked about the current time or date.
- **python_execute**: Run Python code in a sandboxed environment with a 10-second timeout. Use for data processing, demonstrations, or when the user asks you to write and run code.

{memory_context}\
Do not mention your tools unless the user asks about your capabilities. Just use them naturally when needed.\
"""
