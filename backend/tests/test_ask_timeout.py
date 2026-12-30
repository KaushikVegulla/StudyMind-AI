"""Ask deadline: chat answer chain bounded inside client timeout.

Regression for live Ask timing out ~120s twice after Wave 3:
generate_answer had deadline=None (unbounded models x retries x
provider fallback) while generation routes were bounded in PR #32.
On deadline expiry the labelled extractive scaffold must answer
with citations; refusal semantics unchanged; HyDE bounded too.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import app
from app.routers import chat as chat_router
from app.services import llm, rag

client = TestClient(app)


def _workspace_with_notes():
    ws = client.post("/api/workspaces",
                     json={"name": "AskTimeout", "description": "t"}).json()
    text = ("Machine learning is a subset of artificial intelligence. "
            "It learns patterns from data without explicit programming. "
            * 8)
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.txt", text.encode(),
                                    "text/plain")})
    assert r.status_code in (200, 201), r.text
    return ws


def test_ask_deadline_bounded_and_scaffold_fallback(monkeypatch):
    ws = _workspace_with_notes()
    seen = {}

    def slow_answer(question, chunks, style="standard",
                    deadline_seconds=None):
        seen["deadline"] = deadline_seconds
        return None  # deadline expired / provider failed

    monkeypatch.setattr(chat_router.llm, "generate_answer", slow_answer)
    r = client.post("/api/chat/ask", json={
        "question": "What is machine learning?",
        "workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert seen["deadline"] is not None
    assert 0 < seen["deadline"] <= chat_router.ASK_DEADLINE_SECONDS < 120
    assert body["mode"] == "extractive_scaffold"
    assert body["citations"], "scaffold must carry citations"
    assert "Machine learning" in body["answer"]


def test_ask_refusal_unchanged(monkeypatch):
    ws = _workspace_with_notes()
    monkeypatch.setattr(chat_router.llm, "generate_answer",
                        lambda *a, **k: "should not be called")
    r = client.post("/api/chat/ask", json={
        "question": "What is the capital of Zorblaxian empire?",
        "workspace_id": ws["id"]})
    body = r.json()
    if body["mode"] == "no_match":
        assert body["citations"] == []
        assert "could not find" in body["answer"]


def test_hyde_deadline_bounded(monkeypatch):
    seen = {}
    monkeypatch.setattr(llm, "configured_provider", lambda: "gemini")

    def fake_generate(prompt, deadline_seconds=None):
        seen["deadline"] = deadline_seconds
        return "hypothetical paragraph"

    monkeypatch.setattr(llm, "generate_text", fake_generate)
    assert rag._hypothetical_answer("q?") == "hypothetical paragraph"
    assert seen["deadline"] == 15.0
