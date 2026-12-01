"""Persistent cross-conversation memory for Cove Chat.

Uses SQLite FTS5 for fast keyword search over extracted facts.
Memory extraction happens in background after each conversation turn.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import urllib.request
from datetime import datetime

from config import MEMORY_DB, OLLAMA_BASE, CHATS_DIR

_db_lock = threading.Lock()


def _get_db() -> sqlite3.Connection:
    """Get a database connection, creating tables if needed."""
    os.makedirs(os.path.dirname(MEMORY_DB), exist_ok=True)
    conn = sqlite3.connect(MEMORY_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            source TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    # FTS5 virtual table for full-text search
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            content,
            content=memories,
            content_rowid=id
        )
    """)
    # Triggers to keep FTS in sync
    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
            INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
        END;
        CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
            INSERT INTO memories_fts(memories_fts, rowid, content) VALUES('delete', old.id, old.content);
            INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content);
        END;
    """)
    # Chat messages FTS for conversation search
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            ts TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS chat_messages_fts USING fts5(
            content,
            content=chat_messages,
            content_rowid=id
        )
    """)
    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS chat_msg_ai AFTER INSERT ON chat_messages BEGIN
            INSERT INTO chat_messages_fts(rowid, content) VALUES (new.id, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS chat_msg_ad AFTER DELETE ON chat_messages BEGIN
            INSERT INTO chat_messages_fts(chat_messages_fts, rowid, content) VALUES('delete', old.id, old.content);
        END;
    """)
    conn.commit()
    return conn


def list_memories() -> list[dict]:
    """Return all stored memories."""
    with _db_lock:
        conn = _get_db()
        rows = conn.execute(
            "SELECT id, content, source, created_at FROM memories ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def add_memory(content: str, source: str = "") -> int:
    """Add a new memory. Returns the memory ID."""
    now = datetime.now().isoformat()
    with _db_lock:
        conn = _get_db()
        # Check for duplicates (similar content)
        existing = conn.execute(
            "SELECT id FROM memories WHERE content = ?", (content,)
        ).fetchone()
        if existing:
            conn.close()
            return existing["id"]
        cur = conn.execute(
            "INSERT INTO memories (content, source, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (content, source, now, now)
        )
        conn.commit()
        mid = cur.lastrowid
        conn.close()
    return mid


def delete_memory(memory_id: int) -> None:
    """Delete a memory by ID."""
    with _db_lock:
        conn = _get_db()
        conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        conn.commit()
        conn.close()


def get_recent_memories(limit: int = 20) -> str:
    """Get recent memories as a formatted string for the system prompt."""
    with _db_lock:
        conn = _get_db()
        rows = conn.execute(
            "SELECT content FROM memories ORDER BY created_at DESC LIMIT ?",
            (limit,)
        ).fetchall()
        conn.close()
    if not rows:
        return ""
    return "\n".join(f"- {r['content']}" for r in rows)


def search_memories(query: str, limit: int = 10) -> list[dict]:
    """Search memories using FTS5."""
    with _db_lock:
        conn = _get_db()
        try:
            rows = conn.execute("""
                SELECT m.id, m.content, m.source, m.created_at
                FROM memories m
                JOIN memories_fts f ON m.id = f.rowid
                WHERE memories_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """, (query, limit)).fetchall()
        except Exception:
            # Fallback to LIKE search if FTS query is invalid
            rows = conn.execute(
                "SELECT id, content, source, created_at FROM memories WHERE content LIKE ? LIMIT ?",
                (f"%{query}%", limit)
            ).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def index_chat_message(chat_id: str, role: str, content: str, ts: str) -> None:
    """Index a chat message for full-text search."""
    with _db_lock:
        conn = _get_db()
        conn.execute(
            "INSERT INTO chat_messages (chat_id, role, content, ts) VALUES (?, ?, ?, ?)",
            (chat_id, role, content, ts)
        )
        conn.commit()
        conn.close()


def search_chats(query: str, limit: int = 20) -> list[dict]:
    """Search chat messages using FTS5."""
    with _db_lock:
        conn = _get_db()
        try:
            rows = conn.execute("""
                SELECT DISTINCT cm.chat_id,
                       cm.content as snippet,
                       cm.ts
                FROM chat_messages cm
                JOIN chat_messages_fts f ON cm.id = f.rowid
                WHERE chat_messages_fts MATCH ?
                ORDER BY cm.ts DESC
                LIMIT ?
            """, (query, limit)).fetchall()
        except Exception:
            rows = conn.execute("""
                SELECT DISTINCT chat_id, content as snippet, ts
                FROM chat_messages WHERE content LIKE ?
                ORDER BY ts DESC LIMIT ?
            """, (f"%{query}%", limit)).fetchall()
        conn.close()

    # Enrich with chat titles
    results = []
    for r in rows:
        chat_path = os.path.join(CHATS_DIR, f"{r['chat_id']}.json")
        title = r["chat_id"]
        updated_at = r["ts"]
        try:
            with open(chat_path) as f:
                chat_data = json.load(f)
                title = chat_data.get("title", title)
                updated_at = chat_data.get("updated_at", updated_at)
        except Exception:
            pass
        results.append({
            "chat_id": r["chat_id"],
            "title": title,
            "snippet": r["snippet"][:150],
            "updated_at": updated_at,
        })
    return results


MEMORY_EXTRACTION_PROMPT = """\
You are a memory extraction system. Given the following conversation exchange, extract any notable personal facts, preferences, or information that would be useful to remember for future conversations.

Rules:
- Extract ONLY concrete, factual information (names, preferences, projects, locations, etc.)
- Each fact should be a single, concise sentence
- If there are no notable facts to extract, respond with exactly: NONE
- Do NOT extract generic conversation topics or questions
- Do NOT extract information the AI assistant said unless it was confirming something about the user

User said: {user_message}

Assistant said: {assistant_response}

Respond with a JSON array of strings, each being one fact to remember. Example:
["User's name is John", "User prefers Python over JavaScript"]

If no notable facts: NONE"""


def extract_memories_async(model: str, user_message: str, assistant_response: str) -> None:
    """Extract memories from a conversation turn in a background thread."""
    def _do():
        try:
            prompt = MEMORY_EXTRACTION_PROMPT.format(
                user_message=user_message[:1000],
                assistant_response=assistant_response[:1000],
            )
            payload = json.dumps({
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            }).encode()
            req = urllib.request.Request(
                f"{OLLAMA_BASE}/api/chat",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read())

            content = data.get("message", {}).get("content", "").strip()
            if not content or content == "NONE":
                return

            # Try to parse as JSON array
            # Handle various formats the model might return
            try:
                # Find JSON array in the response
                start = content.find("[")
                end = content.rfind("]") + 1
                if start >= 0 and end > start:
                    facts = json.loads(content[start:end])
                    for fact in facts:
                        if isinstance(fact, str) and len(fact.strip()) > 5:
                            add_memory(fact.strip(), source="auto")
            except (json.JSONDecodeError, TypeError):
                # If it's not JSON, try line-by-line
                for line in content.split("\n"):
                    line = line.strip().lstrip("- ").strip()
                    if line and len(line) > 5 and line != "NONE":
                        add_memory(line, source="auto")
        except Exception:
            pass  # Silently fail — memory extraction is best-effort

    threading.Thread(target=_do, daemon=True).start()
