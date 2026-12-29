"""Batch 4, runner-up 2: export downloads.

``GET /api/export/flashcards`` emits the Anki text format exactly
(``#separator:tab`` / ``#html:false`` headers, one front<TAB>back
row per card, newlines as ``<br>``, literal tabs neutralised), and
``GET /api/export/study-pack`` assembles a Markdown file from only
the artefacts that exist — a workspace with no stored summary or
quiz gets a pack without those sections, never placeholder text.
Ownership (Gap 5) applies: another user's workspace is a 404, here
exercised by overriding the ``current_user_id`` dependency.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.repositories import get_repository, reset_repository
from app.services import auth

client = TestClient(app)

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def fresh_repo():
    reset_repository()
    yield
    app.dependency_overrides.pop(auth.current_user_id, None)
    reset_repository()


def _workspace(name="Operating Systems", owner_id=USER_A):
    return get_repository().create_workspace(name, "export test",
                                             owner_id=owner_id)


def _cards(ws_id, cards, document_id=None):
    return get_repository().save_flashcards(ws_id, document_id, cards)


# -- flashcards / Anki TSV -------------------------------------------------

def test_flashcards_tsv_exact_bytes_for_one_card():
    ws = _workspace()
    _cards(ws["id"], [{"front": "What is a\tdeadlock?",
                       "back": "Line one\nLine two"}])
    r = client.get(f"/api/export/flashcards?workspace_id={ws['id']}")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        'attachment; filename="studymind-flashcards-operating-systems.txt"')
    assert r.headers["content-type"].startswith("text/plain")
    # Tab inside the front became a space (it would break the row);
    # the newline in the back became Anki's <br>.
    assert r.text == ("#separator:tab\n"
                      "#html:false\n"
                      "What is a deadlock?\tLine one<br>Line two\n")


def test_flashcards_tsv_rows_and_document_filter():
    repo = get_repository()
    ws = _workspace()
    doc = repo.create_document(
        ws["id"], "notes.pdf", 2,
        [{"page": 1, "index": 0, "text": "chunk text"}])
    _cards(ws["id"], [{"front": "q1", "back": "a1"}], doc["id"])
    _cards(ws["id"], [{"front": "q2", "back": "a2"}])

    r = client.get(f"/api/export/flashcards?workspace_id={ws['id']}")
    lines = r.text.splitlines()
    assert lines[:2] == ["#separator:tab", "#html:false"]
    assert set(lines[2:]) == {"q1\ta1", "q2\ta2"}

    r = client.get(f"/api/export/flashcards?workspace_id={ws['id']}"
                   f"&document_id={doc['id']}")
    assert r.status_code == 200
    assert r.text.splitlines()[2:] == ["q1\ta1"]


def test_flashcards_empty_deck_is_an_honest_400():
    ws = _workspace()
    r = client.get(f"/api/export/flashcards?workspace_id={ws['id']}")
    assert r.status_code == 400
    assert "No flashcards" in r.json()["detail"]


def test_export_unknown_workspace_and_document_404():
    ws = _workspace()
    _cards(ws["id"], [{"front": "q", "back": "a"}])
    assert client.get(
        "/api/export/flashcards?workspace_id=nope").status_code == 404
    assert client.get(
        "/api/export/study-pack?workspace_id=nope").status_code == 404
    r = client.get(f"/api/export/flashcards?workspace_id={ws['id']}"
                   "&document_id=nope")
    assert r.status_code == 404


# -- study pack --------------------------------------------------------------

def _seed_full_workspace():
    repo = get_repository()
    ws = _workspace()
    repo.create_document(ws["id"], "os-notes.pdf", 3,
                         [{"page": 1, "index": 0, "text": "deadlock text"}],
                         extractor="pypdf")
    _cards(ws["id"], [{"front": "What is a deadlock?",
                       "back": "Processes waiting in a circle."}])
    # Stored under different counts on purpose: the pack must find
    # them without knowing which count a past generation used.
    repo.save_generated(ws["id"], None, "summary", 5,
                        {"summary": "Deadlocks need four conditions.",
                         "mode": "llm", "sources": [1]},
                        owner_id=USER_A)
    repo.save_generated(ws["id"], None, "quiz", 7,
                        {"quiz": [{"question": "Which is a deadlock "
                                               "condition?",
                                   "options": ["Circular wait", "Preemption"],
                                   "answer": "Circular wait"}],
                         "mode": "llm"}, owner_id=USER_A)
    return ws


def test_study_pack_includes_what_exists():
    ws = _seed_full_workspace()
    r = client.get(f"/api/export/study-pack?workspace_id={ws['id']}")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == (
        'attachment; filename="studymind-study-pack-operating-systems.md"')
    assert r.headers["content-type"].startswith("text/markdown")
    body = r.text
    assert body.startswith("# Study pack — Operating Systems")
    assert "generated from the documents in this workspace" in body
    assert "- **os-notes.pdf** — 3 page(s), 1 chunks (extractor: pypdf)" in body
    assert "## Summary" in body
    assert "Deadlocks need four conditions." in body
    assert "**Q1.** What is a deadlock?" in body
    assert "**A1.** Processes waiting in a circle." in body
    assert "## Quiz" in body
    assert "**1. Which is a deadlock condition?**" in body
    assert "- **Answer:** Circular wait" in body


def test_study_pack_omits_missing_sections():
    repo = get_repository()
    ws = _workspace("Bare Workspace")
    repo.create_document(ws["id"], "only.pdf", 1,
                         [{"page": 1, "index": 0, "text": "some text"}])
    r = client.get(f"/api/export/study-pack?workspace_id={ws['id']}")
    assert r.status_code == 200
    body = r.text
    assert "## Documents" in body
    assert "## Summary" not in body
    assert "## Flashcards" not in body
    assert "## Quiz" not in body


# -- ownership (Gap 5) -------------------------------------------------------

def test_export_respects_workspace_ownership():
    ws = _workspace("Someone Elses", owner_id=USER_B)
    _cards(ws["id"], [{"front": "q", "back": "a"}])

    app.dependency_overrides[auth.current_user_id] = lambda: USER_A
    assert client.get(
        f"/api/export/flashcards?workspace_id={ws['id']}").status_code == 404
    assert client.get(
        f"/api/export/study-pack?workspace_id={ws['id']}").status_code == 404

    app.dependency_overrides[auth.current_user_id] = lambda: USER_B
    assert client.get(
        f"/api/export/flashcards?workspace_id={ws['id']}").status_code == 200
    assert client.get(
        f"/api/export/study-pack?workspace_id={ws['id']}").status_code == 200
