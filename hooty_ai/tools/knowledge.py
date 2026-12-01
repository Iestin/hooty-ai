"""Search the user's uploaded documents."""

from __future__ import annotations

from ..knowledge import format_results
from .base import ToolContext, tool


@tool(
    "Search the user's knowledge base (documents they uploaded). Use when they ask about "
    "their documents, notes, or files, or about something those documents likely cover.",
    params={"query": {"type": "string", "description": "What to look for"}},
    required=("query",),
    enabled_if=lambda ctx: ctx.knowledge.count() > 0,
)
def search_knowledge(ctx: ToolContext, query: str) -> str:
    return format_results(query, ctx.knowledge.search(query))
