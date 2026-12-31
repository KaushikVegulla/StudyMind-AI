"""Wave 0 citation quality: one citation slot per parent passage.

Live defect: duplicate page-1 citation cards — several children of
one parent filled top_k, all expanding to the same context_text.
Dedupe by parent_id must run before the top_k cutoff, the
extractive fallback must read parent context_text, and citations
must carry the section name.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import app
from app.routers import chat as chat_router
from app.services import embeddings, rag

client = TestClient(app)


def _child(cid, parent_id, text, section="Intro"):
    return {"id": cid, "parent_id": parent_id, "document_id": "doc1",
            "filename": "notes.docx", "page": 1, "index": 0,
            "text": text, "section": section, "keyword_score": 3}


def test_dedupe_by_parent_keeps_best_child_and_childless():
    chunks = [
        _child("c1", "p1", "best child of p1"),
        _child("c2", "p1", "second child of p1"),
        {"id": "solo", "parent_id": None, "document_id": "doc1",
         "filename": "notes.docx", "page": 1, "index": 9,
         "text": "childless chunk", "section": ""},
        _child("c3", "p2", "child of p2"),
        _child("c4", "p1", "third child of p1"),
    ]
    kept = rag.dedupe_by_parent(chunks)
    assert [c["id"] for c in kept] == ["c1", "solo", "c3"]


class _DupRepo:
    """Keyword pool where one parent's children crowd the top ranks."""

    def search_by_keyword(self, question, workspace_id, top_k=20,
                          owner_id=None, searchable_only=True):
        hits = [_child(f"c{i}", "p1", f"machine learning child {i}")
                for i in range(6)]
        hits += [_child(f"d{i}", f"p{i + 2}",
                        f"machine learning parent {i + 2}",
                        section=f"Section {i + 2}")
                 for i in range(4)]
        return hits[:top_k]

    def get_chunks_by_ids(self, ids, owner_id=None):
        return [{"id": pid, "text": f"full parent text {pid}"}
                for pid in ids]


def test_retrieve_returns_zero_duplicate_parents(monkeypatch):
    monkeypatch.setattr(embeddings, "embeddings_available",
                        lambda: False)
    chunks, mode = rag.retrieve("machine learning", "ws1", _DupRepo(),
                                top_k=4, owner_id="u1")
    assert mode == "keyword"
    assert len(chunks) == 4, "freed slots go to distinct parents"
    parent_ids = [c.get("parent_id") or c["id"] for c in chunks]
    assert len(set(parent_ids)) == len(parent_ids), parent_ids
    # Best child of the crowded parent survives, with parent context.
    assert chunks[0]["id"] == "c0"
    assert chunks[0]["context_text"] == "full parent text p1"


def test_citation_carries_section_name():
    chunk = _child("c1", "p1", "quoted child text",
                   section="Machine Learning Lifecycle")
    citation = rag.citation_for(rag.assign_source_ids([chunk])[0])
    assert citation["section"] == "Machine Learning Lifecycle"
    assert citation["document"] == "notes.docx"
    assert citation["page"] == 1


def test_extractive_fallback_uses_parent_context(monkeypatch):
    ws = client.post("/api/workspaces",
                     json={"name": "Wave0", "description": "t"}).json()
    chunk = _child("c1", "p1", "small child snippet",
                   section="Deep Learning")
    chunk["context_text"] = ("PARENT PASSAGE: deep learning uses "
                             "many layers and large datasets.")
    monkeypatch.setattr(
        chat_router.rag, "retrieve",
        lambda *a, **k: ([chunk], "keyword"))
    monkeypatch.setattr(chat_router.llm, "generate_answer",
                        lambda *a, **k: None)
    r = client.post("/api/chat/ask", json={
        "question": "Why is deep learning deep?",
        "workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    assert "PARENT PASSAGE" in body["answer"]
    assert "small child snippet" not in body["answer"]
    assert body["citations"][0]["section"] == "Deep Learning"
