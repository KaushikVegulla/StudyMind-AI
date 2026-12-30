"""Batch 4, Gap 2: Socratic tutor answer style.

The style is a prompt-level delivery change on the existing chat
flow (the Khanmigo pattern: hint + guiding question, not the direct
answer). These tests pin: the style is accepted and validated like
the other styles, its instructions actually reach the prompt the
LLM sees (alongside the unchanged grounding/citation rules), a
socratic chat round-trip returns citations, refusal is unchanged
when nothing matches, and the extractive fallback stays honestly
labelled instead of faking tutor behaviour.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository
from app.services import llm, rag

client = TestClient(app)


def _workspace_with_doc(text="A stack is a LIFO structure. Push adds an "
                             "item and pop removes the top item."):
    repo = get_repository()
    ws = repo.create_workspace("Socratic Test", "isolated", owner_id=TEST_USER_ID)
    doc = repo.create_document(ws["id"], "socratic.pdf", 1, [
        {"page": 1, "index": 0, "text": text, "embedding": None},
    ])
    return repo, ws, doc


def test_socratic_instructions_reach_prompt_builder():
    chunks = [{"filename": "dsa.pdf", "page": 1, "index": 0,
               "text": "A stack is LIFO."}]
    prompt = rag.build_prompt("What is a stack?", chunks, style="socratic")
    assert "socratic" in prompt
    # The tutor contract: hint + guiding question, no direct answer,
    # with the explicit-ask exception.
    assert "Do NOT give the final or direct answer" in prompt
    assert "guiding question" in prompt
    assert "just be told the answer" in prompt
    # Grounding rules are unchanged in socratic mode.
    assert "Never invent" in prompt and "[S1]" in prompt
    assert "I could not find this in your uploaded material." in prompt
    # Other styles do not leak the socratic instructions.
    standard = rag.build_prompt("What is a stack?", chunks)
    assert "socratic" not in standard


def test_socratic_is_a_known_style_and_unknown_falls_back():
    assert "socratic" in rag.ANSWER_STYLES
    chunks = [{"filename": "dsa.pdf", "page": 1, "index": 0,
               "text": "A stack is LIFO."}]
    prompt = rag.build_prompt("What is a stack?", chunks, style="poetic")
    assert "socratic" not in prompt


def test_generate_answer_passes_socratic_style(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    seen = {}

    def fake_generate(prompt, **kwargs):
        seen["p"] = prompt
        return "Think about the order items leave. What comes out first?"

    monkeypatch.setattr(llm, "generate_text", fake_generate)
    chunks = [{"filename": "dsa.pdf", "page": 1, "index": 0,
               "text": "A stack is LIFO."}]
    out = llm.generate_answer("What is a stack?", chunks, style="socratic")
    assert out.startswith("Think about")
    assert "Style: socratic" in seen["p"]


def test_chat_accepts_socratic_and_returns_citations(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(
        llm, "generate_text",
        lambda prompt, **kwargs: "Hint: look at which end items leave from [S1]. "
                       "Which item do you think comes out first?")
    _repo, ws, _doc = _workspace_with_doc()
    resp = client.post("/api/chat/ask",
                       json={"question": "What is a stack?",
                             "workspace_id": ws["id"],
                             "style": "socratic"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["style"] == "socratic"
    assert body["mode"] == "llm"
    assert body["citations"], "socratic answers still cite their sources"
    assert body["citations"][0]["document"] == "socratic.pdf"


def test_chat_refusal_unchanged_for_socratic():
    _repo, ws, _doc = _workspace_with_doc()
    body = client.post("/api/chat/ask",
                       json={"question": "What is the capital of France?",
                             "workspace_id": ws["id"],
                             "style": "socratic"}).json()
    assert body["mode"] == "no_match"
    assert body["citations"] == []


def test_socratic_extractive_fallback_is_labelled_not_faked(monkeypatch):
    # No LLM configured: the fallback must stay the labelled
    # extractive scaffold, not pretend to be tutoring.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "generate_text", lambda prompt: None)
    _repo, ws, _doc = _workspace_with_doc()
    body = client.post("/api/chat/ask",
                       json={"question": "What is a stack?",
                             "workspace_id": ws["id"],
                             "style": "socratic"}).json()
    assert body["mode"] == "extractive_scaffold"
    assert body["style"] == "socratic"
