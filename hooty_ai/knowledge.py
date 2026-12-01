"""Knowledge base: your uploaded documents, split into chunks and searchable by keyword.

Search uses SQLite's FTS5 full-text index with BM25 ranking (the classic search-engine
scoring: words that are rare across documents but frequent in a chunk score highest).
No embeddings or extra services are needed.
"""

from __future__ import annotations

import io
import logging
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

CHUNK_WORDS = 375  # ~500 tokens
OVERLAP_WORDS = 40
MAX_RESULT_CHARS = 1500

TEXT_EXTENSIONS = {
    ".txt", ".md", ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".xml", ".csv", ".sh", ".rb", ".go", ".rs", ".java", ".c", ".cpp", ".h",
    ".css", ".sql", ".html", ".htm",
}  # fmt: skip
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | {".pdf"}

# Common words that would match almost every chunk and drown out the useful ones.
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from", "how",
    "i", "in", "is", "it", "me", "my", "of", "on", "or", "our", "say", "says", "that",
    "the", "this", "to", "was", "what", "whats", "when", "where", "which", "who", "why",
    "with", "you", "your", "about", "tell", "s",
}  # fmt: skip

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    content TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    content, content=chunks, content_rowid=id
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, content) VALUES ('delete', old.id, old.content);
END;
"""


class KnowledgeError(ValueError):
    """An upload that can't be indexed (unsupported type, unreadable, or empty)."""


class KnowledgeBase:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # ── Documents ─────────────────────────────────────────────────────

    def add(self, filename: str, data: bytes) -> dict:
        """Index a document, replacing any earlier one with the same name."""
        filename = Path(filename).name  # never trust a client-supplied path
        text = extract_text(filename, data)
        chunks = chunk_text(text)
        if not chunks:
            raise KnowledgeError(f"No readable text found in {filename}")

        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM chunks WHERE doc_id IN (SELECT id FROM documents WHERE filename = ?)",
                (filename,),
            )
            conn.execute("DELETE FROM documents WHERE filename = ?", (filename,))
            doc_id = conn.execute(
                "INSERT INTO documents (filename, size, chunk_count, added_at) VALUES (?, ?, ?, ?)",
                (filename, len(data), len(chunks), datetime.now().astimezone().isoformat()),
            ).lastrowid
            conn.executemany(
                "INSERT INTO chunks (doc_id, position, content) VALUES (?, ?, ?)",
                [(doc_id, i, chunk) for i, chunk in enumerate(chunks)],
            )
        log.info("Indexed %s (%d chunks)", filename, len(chunks))
        return {"id": doc_id, "filename": filename, "chunks": len(chunks)}

    def documents(self) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM documents ORDER BY added_at DESC").fetchall()
        return [dict(row) for row in rows]

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    def delete(self, doc_id: int) -> bool:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            return conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,)).rowcount > 0

    # ── Search ────────────────────────────────────────────────────────

    def search(self, query: str, limit: int = 5) -> list[dict]:
        """Best-matching chunks for a question, most relevant first."""
        match = to_fts_query(query)
        if not match:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT d.filename, c.position, c.content
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.id = c.doc_id
                WHERE chunks_fts MATCH ?
                ORDER BY bm25(chunks_fts)
                LIMIT ?
                """,
                (match, limit),
            ).fetchall()
        return [dict(row) for row in rows]


def to_fts_query(query: str) -> str:
    """Turn a natural question into a safe FTS5 query: any of its meaningful words.

    Each word is quoted, so punctuation in the question ("what's", "C++") can't break
    FTS5's query syntax.
    """
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOPWORDS]
    unique = list(dict.fromkeys(words))  # keep order, drop repeats
    return " OR ".join(f'"{w}"' for w in unique)


def format_results(query: str, results: list[dict]) -> str:
    if not results:
        return f'[No results in the knowledge base for: "{query}"]'
    lines = [
        f'Knowledge base results for "{query}".',
        "Cite them by filename only; these files have no URLs.\n",
    ]
    for r in results:
        lines += [
            f"From {r['filename']} (part {r['position'] + 1}):",
            r["content"][:MAX_RESULT_CHARS],
            "",
        ]
    return "\n".join(lines)


def extract_text(filename: str, data: bytes) -> str:
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise KnowledgeError(f"Unsupported file type '{extension}'. Supported: {supported}")
    if extension == ".pdf":
        return _pdf_text(data)
    text = data.decode("utf-8", errors="replace")
    if extension in (".html", ".htm"):
        text = re.sub(r"<[^>]+>", " ", text)
    return text


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as e:
        raise KnowledgeError(
            "PDF support needs the 'pdf' extra: pip install 'hooty-ai[pdf]'"
        ) from e
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, ValueError) as e:
        raise KnowledgeError(f"Could not read PDF: {e}") from e


def chunk_text(text: str) -> list[str]:
    """Split text into overlapping chunks of ~CHUNK_WORDS words.

    The overlap keeps a sentence that straddles a boundary findable from either side.
    """
    words = text.split()
    if not words:
        return []
    step = CHUNK_WORDS - OVERLAP_WORDS
    return [
        " ".join(words[start : start + CHUNK_WORDS])
        for start in range(0, max(len(words) - OVERLAP_WORDS, 1), step)
    ]
