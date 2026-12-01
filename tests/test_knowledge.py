import io

import pytest

from hooty_ai.knowledge import (
    CHUNK_WORDS,
    KnowledgeBase,
    KnowledgeError,
    chunk_text,
    to_fts_query,
)


@pytest.fixture
def kb(tmp_path) -> KnowledgeBase:
    return KnowledgeBase(tmp_path / "knowledge.db")


def ask(client, model, text):
    return client.post(
        "/api/chat", json={"model": model, "messages": [{"role": "user", "content": text}]}
    )


def minimal_pdf(text: str) -> bytes:
    """A tiny valid one-page PDF containing `text`."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref_at = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    pdf += b"trailer\n<< /Root 1 0 R /Size %d >>\n" % (len(objects) + 1)
    pdf += b"startxref\n%d\n%%%%EOF\n" % xref_at
    return bytes(pdf)


def test_chunks_overlap_and_cover_everything():
    words = [f"w{i}" for i in range(1000)]
    chunks = chunk_text(" ".join(words))
    assert len(chunks) == 3
    assert all(len(c.split()) <= CHUNK_WORDS for c in chunks)
    assert chunks[-1].split()[-1] == "w999"
    assert chunks[0].split()[-1] in chunks[1].split()  # overlap


def test_fts_query_survives_punctuation():
    assert to_fts_query("What's in my C++ notes?") == '"c" OR "notes"'
    assert to_fts_query("the of and") == ""


def test_add_search_delete(kb):
    kb.add("pets.md", b"My dog Biscuit loves the beach. The cat ignores everyone.")
    kb.add("work.txt", b"Quarterly report is due on Friday.")
    results = kb.search("Where does Biscuit like to go?")
    assert [r["filename"] for r in results] == ["pets.md"]
    doc_id = kb.documents()[-1]["id"]
    assert kb.delete(doc_id)
    assert kb.search("Biscuit") == []
    assert kb.count() == 1


def test_reuploading_replaces_the_document(kb):
    kb.add("notes.txt", b"old content about apples")
    kb.add("notes.txt", b"new content about pears")
    assert kb.count() == 1
    assert kb.search("apples") == []
    assert kb.search("pears")


def test_rejects_unsupported_and_empty_files(kb):
    with pytest.raises(KnowledgeError, match="Unsupported"):
        kb.add("photo.png", b"\x89PNG")
    with pytest.raises(KnowledgeError, match="No readable text"):
        kb.add("blank.txt", b"   ")


def test_strips_client_paths_from_filenames(kb):
    assert kb.add("../../etc/evil.txt", b"hello there")["filename"] == "evil.txt"


def test_reads_pdf(kb):
    kb.add("letter.pdf", minimal_pdf("Biscuit visited the vet"))
    assert kb.search("vet")[0]["filename"] == "letter.pdf"


# ── HTTP API ──────────────────────────────────────────────────────────


def test_upload_list_search_delete_over_http(client):
    response = client.post(
        "/api/knowledge", data={"file": (io.BytesIO(b"Biscuit eats kibble"), "dog.txt")}
    )
    assert response.status_code == 200
    docs = client.get("/api/knowledge").get_json()
    assert docs[0]["filename"] == "dog.txt"
    assert client.get("/api/knowledge/search?q=kibble").get_json()[0]["filename"] == "dog.txt"
    assert client.delete(f"/api/knowledge/{docs[0]['id']}").status_code == 200
    assert client.get("/api/knowledge").get_json() == []


def test_upload_errors_over_http(client):
    assert client.post("/api/knowledge", data={}).status_code == 400
    bad = client.post("/api/knowledge", data={"file": (io.BytesIO(b"x"), "a.exe")})
    assert "Unsupported" in bad.get_json()["error"]


# ── In chat ───────────────────────────────────────────────────────────


def test_search_tool_offered_only_when_documents_exist(client, ollama, app):
    ollama.reply_text("ok")
    client.post(
        "/api/chat", json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}]}
    )
    offered = [t["function"]["name"] for t in ollama.chat_requests()[0]["tools"]]
    assert "search_knowledge" not in offered

    app.extensions["hooty"].toolbox.ctx.knowledge.add("dog.txt", b"Biscuit eats kibble")
    ollama.reply_tool_call("search_knowledge", {"query": "what does biscuit eat"})
    ollama.reply_text("Kibble.")
    client.post(
        "/api/chat", json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "?"}]}
    )
    assert "kibble" in ollama.chat_requests()[2]["messages"][-1]["content"]


def test_documents_injected_for_non_tool_model(client, ollama, app):
    app.extensions["hooty"].toolbox.ctx.knowledge.add("dog.txt", b"Biscuit eats kibble")
    ollama.reply_text("Kibble.")
    question = "According to my notes, what does Biscuit eat?"
    client.post(
        "/api/chat",
        json={"model": "gemma3:12b", "messages": [{"role": "user", "content": question}]},
    )
    assert "Biscuit eats kibble" in ollama.chat_requests()[0]["messages"][0]["content"]
