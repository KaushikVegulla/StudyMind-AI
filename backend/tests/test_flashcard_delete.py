"""Flashcard deletion: DELETE /api/generate/flashcards/{id}.

Like documents, flashcards had no delete path. Deleting removes just
the card, 404s unknown ids, and honours the Gap 5 ownership rule.
"""
from fastapi.testclient import TestClient

from app.main import app
from app.repositories import get_repository
from app.services.auth import current_user_id

client = TestClient(app)


def _workspace_with_cards() -> tuple[str, list[dict]]:
    r = client.post("/api/workspaces",
                    json={"name": "Cards U", "description": ""})
    assert r.status_code == 201
    ws = r.json()["id"]
    repo = get_repository()
    cards = repo.save_flashcards(ws, None, [
        {"front": "Q1", "back": "A1"},
        {"front": "Q2", "back": "A2"},
    ])
    return ws, cards


def test_delete_removes_only_that_card():
    ws, cards = _workspace_with_cards()
    r = client.delete(f"/api/generate/flashcards/{cards[0]['id']}")
    assert r.status_code == 204
    due = client.get(
        f"/api/generate/flashcards/due?workspace_id={ws}").json()
    fronts = {c["front"] for c in due["flashcards"]}
    assert fronts == {"Q2"}


def test_delete_unknown_flashcard_404():
    r = client.delete("/api/generate/flashcards/nope")
    assert r.status_code == 404


def test_delete_other_users_flashcard_404():
    ws, cards = _workspace_with_cards()
    repo = get_repository()
    repo.workspaces[ws]["owner_id"] = "owner-1"  # in-memory repo
    app.dependency_overrides[current_user_id] = lambda: "intruder-2"
    try:
        r = client.delete(f"/api/generate/flashcards/{cards[0]['id']}")
        assert r.status_code == 404
        # Still there for its owner (anonymous-scoped reads hide it).
        assert repo.get_flashcard(cards[0]["id"],
                                  owner_id="owner-1") is not None
    finally:
        app.dependency_overrides.pop(current_user_id, None)
