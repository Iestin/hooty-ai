"""Context injection for models WITHOUT native tool calling.

These models can't ask for a tool, so we guess from the user's message which tools
would help, run them up front, and add the results to the system prompt. The rules
only fire on clear signals, to avoid slowing down ordinary questions.
"""

from __future__ import annotations

import logging
import re

from .knowledge import format_results
from .tools import ToolBox
from .tools.calc import evaluate
from .tools.memory import format_memories

log = logging.getLogger(__name__)

# Clearly time-sensitive wording, or an explicit request to search.
_SEARCH = re.compile(
    r"\b(today|tonight|yesterday|tomorrow|current(ly)?|latest|recent(ly)?|right now|"
    r"this (week|month|year)|news|headlines?|breaking|weather|forecast|stock price|"
    r"exchange rate|score|standings|released?|who (is|was|are) the|"
    r"search( the web)?( for)?|look up|google)\b|\b20[2-9][0-9]\b",
    re.IGNORECASE,
)
# Creative or coding requests never need a search, even if they say "latest".
_NO_SEARCH = re.compile(
    r"\bwrite (me )?(a |an )?(poem|haiku|story|song|essay|code|function|script|class)\b|"
    r"\b(translate|summari[sz]e|rewrite|refactor)\b|```",
    re.IGNORECASE,
)
# An arithmetic expression: numbers joined by operators, e.g. "15 * 4" or "(2+3)^2".
_EXPRESSION = re.compile(r"[\d.(][\d.\s+\-*/^%()]*[+\-*/^%][\d.\s+\-*/^%()]*[\d.)]")
_URL = re.compile(r"https?://[^\s<>\"')]+")
# ~/x or an absolute path with at least two parts (/a/b), so a lone "/" or "/api" is ignored.
_PATH = re.compile(r"(?<![\w:/])(?:~|/[\w.-]+)(?:/[\w.-]+)+/?")
_FILE_INTENT = re.compile(
    r"\b(read|open|show|cat|view|look at|check|summari[sz]e|what.?s in|contents? of)\b",
    re.IGNORECASE,
)

_KNOWLEDGE = re.compile(
    r"\b(my|our|the) (notes?|docs?|documents?|files?|uploads?|pdfs?)\b|"
    r"\b(uploaded|knowledge base|according to)\b",
    re.IGNORECASE,
)
# "remember that my dog is called Biscuit", "please remember I prefer metric"
_REMEMBER = re.compile(
    r"^\s*(?:please\s+)?remember\s+(?:that\s+)?(?P<fact>.{3,300}?)[.!]?\s*$", re.IGNORECASE
)

MAX_URLS = 2
MAX_PATHS = 3


def needs_search(message: str) -> bool:
    return bool(_SEARCH.search(message)) and not _NO_SEARCH.search(message)


def find_expression(message: str) -> str | None:
    match = _EXPRESSION.search(message)
    if not match:
        return None
    expression = match.group().strip().rstrip(".")
    # A lone hyphen is usually a date or range ("2026-12-01", "3-5 days"), not subtraction.
    if not re.search(r"[+*/^%]", expression) and " - " not in expression:
        return None
    return expression.replace("^", "**")


def find_urls(message: str) -> list[str]:
    return _URL.findall(message)[:MAX_URLS]


def find_paths(message: str) -> list[str]:
    """Paths the user asked to look at (a path alone, without a verb, is ignored)."""
    if not _FILE_INTENT.search(message):
        return []
    return _PATH.findall(message)[:MAX_PATHS]


def find_fact_to_remember(message: str) -> str | None:
    """The fact in a "remember that ..." message, or None."""
    match = _REMEMBER.match(message)
    return match.group("fact").strip() if match else None


def memory_key(fact: str) -> str:
    """A short key for a fact: its first few meaningful words, e.g. 'dog_called_biscuit'."""
    words = [w for w in re.findall(r"[a-z0-9]+", fact.lower()) if w not in _KEY_SKIP]
    return "_".join(words[:4]) or "note"


_KEY_SKIP = {"my", "i", "the", "a", "an", "is", "am", "are", "that", "to"}


def build_context(toolbox: ToolBox, message: str, auto_search: bool, max_chars: int) -> str:
    """Run the tools the message seems to need and return text for the system prompt."""
    parts = [f"Current date/time: {toolbox.run('get_current_datetime', {})}"]

    fact = find_fact_to_remember(message)
    if fact:
        saved = toolbox.ctx.memory.store(memory_key(fact), fact)
        parts.append(f"You just saved this to memory at the user's request: {saved}")

    memories = toolbox.ctx.memory.all()
    if memories:
        parts.append("Things you remember about the user:\n" + format_memories(memories))

    if auto_search and message and needs_search(message):
        log.info("Auto-search for: %s", message[:80])
        results = toolbox.run("web_search", {"query": message, "num_results": 3})
        parts.append(f"--- Web search results ---\n{results}\n--- End search results ---")

    if message and _KNOWLEDGE.search(message) and toolbox.ctx.knowledge.count():
        results = toolbox.ctx.knowledge.search(message, limit=3)
        if results:
            text = format_results(message, results)
            parts.append(f"--- From the user's documents ---\n{text}\n--- End documents ---")

    expression = find_expression(message)
    if expression:
        parts.append(f"--- Calculation ---\n{evaluate(expression)}\n--- End calculation ---")

    for url in find_urls(message):
        page = toolbox.run("read_webpage", {"url": url, "max_chars": 2000})
        parts.append(f"--- Webpage ---\n{page}\n--- End webpage ---")

    for path in find_paths(message):
        tool = "list_files" if path.endswith("/") else "read_file"
        content = toolbox.run(tool, {"path": path, "max_chars": 3000})
        if content.startswith("[Not a file"):
            content = toolbox.run("list_files", {"path": path})
        parts.append(f"--- Local file ---\n{content}\n--- End file ---")

    context = "\n\n".join(parts)
    if len(context) > max_chars:
        context = context[:max_chars] + "\n\n[...context truncated to fit the model's window]"
    return context
