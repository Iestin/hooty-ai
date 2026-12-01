"""Personal knowledge base with BM25 retrieval via SQLite FTS5.

Documents are ingested from ~/cove-chat/knowledge/, chunked,
and indexed for search. A search_knowledge tool is registered
for the model to call when users ask about their documents.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from datetime import datetime

from config import KNOWLEDGE_DIR, KNOWLEDGE_DB

_db_lock = threading.Lock()

# ── Database ──────────────────────────────────────────────────────────────────

def _get_db() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(KNOWLEDGE_DB), exist_ok=True)
    conn = sqlite3.connect(KNOWLEDGE_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            content TEXT NOT NULL,
            size INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            content,
            content=chunks,
            content_rowid=id
        )
    """)
    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
            INSERT INTO chunks_fts(rowid, content) VALUES (new.id, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, content) VALUES('delete', old.id, old.content);
        END;
    """)
    conn.commit()
    return conn


# ── Text extraction ───────────────────────────────────────────────────────────

def _extract_text(filename: str, data: bytes) -> str:
    """Extract text from file based on extension."""
    ext = os.path.splitext(filename)[1].lower()

    if ext in (".txt", ".md", ".py", ".js", ".ts", ".json", ".yaml", ".yml",
               ".sh", ".rb", ".go", ".rs", ".java", ".c", ".cpp", ".h",
               ".css", ".html", ".sql", ".csv", ".toml", ".ini", ".xml",
               ".jsx", ".tsx", ".env"):
        return data.decode("utf-8", errors="replace")

    if ext == ".pdf":
        try:
            # Try pdfplumber first
            import pdfplumber
            import io
            pages = []
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                for page in pdf.pages:
                    text = page.extract_text()
                    if text:
                        pages.append(text)
            return "\n\n".join(pages)
        except ImportError:
            pass
        try:
            # Fallback: PyPDF2
            import PyPDF2
            import io
            reader = PyPDF2.PdfReader(io.BytesIO(data))
            return "\n\n".join(
                page.extract_text() or "" for page in reader.pages
            )
        except ImportError:
            return "[PDF support requires pdfplumber or PyPDF2]"

    if ext in (".html", ".htm"):
        try:
            import trafilatura
            text = trafilatura.extract(data.decode("utf-8", errors="replace"))
            if text:
                return text
        except ImportError:
            pass
        # Simple fallback: strip HTML tags
        return re.sub(r"<[^>]+>", " ", data.decode("utf-8", errors="replace"))

    return data.decode("utf-8", errors="replace")


# ── Chunking ──────────────────────────────────────────────────────────────────

def _chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    """Split text into ~chunk_size token chunks with overlap.

    Uses a simple word-based approximation (1 token ≈ 0.75 words).
    """
    words = text.split()
    words_per_chunk = int(chunk_size * 0.75)  # rough token-to-word ratio
    overlap_words = int(overlap * 0.75)

    if len(words) <= words_per_chunk:
        return [text] if text.strip() else []

    chunks = []
    i = 0
    while i < len(words):
        end = min(i + words_per_chunk, len(words))
        chunk = " ".join(words[i:end])
        if chunk.strip():
            chunks.append(chunk)
        if end >= len(words):
            break
        i = end - overlap_words

    return chunks


# ── Public API ────────────────────────────────────────────────────────────────

def ingest_file(filename: str, data: bytes) -> dict:
    """Ingest a file into the knowledge base."""
    text = _extract_text(filename, data)
    if not text.strip():
        return {"filename": filename, "status": "empty", "chunks": 0}

    chunks = _chunk_text(text)
    now = datetime.now().isoformat()

    with _db_lock:
        conn = _get_db()
        # Remove old version of same file
        old = conn.execute("SELECT id FROM documents WHERE filename = ?", (filename,)).fetchone()
        if old:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (old["id"],))
            conn.execute("DELETE FROM documents WHERE id = ?", (old["id"],))

        cur = conn.execute(
            "INSERT INTO documents (filename, content, size, created_at) VALUES (?, ?, ?, ?)",
            (filename, text[:500], len(data), now)
        )
        doc_id = cur.lastrowid

        for i, chunk in enumerate(chunks):
            conn.execute(
                "INSERT INTO chunks (doc_id, chunk_index, content) VALUES (?, ?, ?)",
                (doc_id, i, chunk)
            )
        conn.commit()
        conn.close()

    return {"filename": filename, "status": "indexed", "chunks": len(chunks)}


def list_documents() -> list[dict]:
    """List all indexed documents."""
    with _db_lock:
        conn = _get_db()
        rows = conn.execute("""
            SELECT d.id, d.filename, d.size, d.created_at,
                   COUNT(c.id) as chunk_count
            FROM documents d
            LEFT JOIN chunks c ON c.doc_id = d.id
            GROUP BY d.id
            ORDER BY d.created_at DESC
        """).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def delete_document(doc_id: int) -> None:
    """Delete a document and its chunks."""
    with _db_lock:
        conn = _get_db()
        conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        conn.commit()
        conn.close()


def search_knowledge(query: str, limit: int = 5) -> str:
    """Search the knowledge base using BM25. Returns formatted results."""
    with _db_lock:
        conn = _get_db()
        try:
            rows = conn.execute("""
                SELECT c.content, d.filename, c.chunk_index
                FROM chunks c
                JOIN chunks_fts f ON c.id = f.rowid
                JOIN documents d ON c.doc_id = d.id
                WHERE chunks_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """, (query, limit)).fetchall()
        except Exception:
            rows = conn.execute("""
                SELECT c.content, d.filename, c.chunk_index
                FROM chunks c
                JOIN documents d ON c.doc_id = d.id
                WHERE c.content LIKE ?
                LIMIT ?
            """, (f"%{query}%", limit)).fetchall()
        conn.close()

    if not rows:
        return f'[No results found in knowledge base for: "{query}"]'

    lines = [f'Knowledge base results for "{query}":\n']
    for r in rows:
        lines.append(f"From: {r['filename']} (chunk {r['chunk_index']})")
        lines.append(r["content"][:1500])
        lines.append("")

    return "\n".join(lines)


def reindex_all() -> None:
    """Re-scan the knowledge directory and index all files."""
    os.makedirs(KNOWLEDGE_DIR, exist_ok=True)
    for fname in os.listdir(KNOWLEDGE_DIR):
        fpath = os.path.join(KNOWLEDGE_DIR, fname)
        if not os.path.isfile(fpath):
            continue
        with open(fpath, "rb") as f:
            data = f.read()
        ingest_file(fname, data)


# ── Tool definition for tool registry ─────────────────────────────────────────

KNOWLEDGE_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "search_knowledge",
        "description": "Search the user's personal knowledge base (uploaded documents). Use when the user asks about their documents, files, or notes they've previously uploaded.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query to find relevant document chunks",
                },
            },
            "required": ["query"],
        },
    },
}


def register_knowledge_tool():
    """Register the knowledge search tool with the tool registry."""
    try:
        from tools import register_tool
        register_tool("search_knowledge", search_knowledge, KNOWLEDGE_TOOL_DEF)
    except Exception:
        pass


# Auto-register on import
register_knowledge_tool()
