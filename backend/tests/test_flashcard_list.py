"""Listing all flashcards: GET /api/generate/flashcards.

The due list only shows cards that are due; analytics and export
already used the repository's list internally, but no endpoint
exposed every card (including reviewed, not-yet-due ones) with ids.
"""
from fastapi.testclient import TestClient

from app.main import app
from app.repositories import get_repository

client = TestClient(app)


def test_list_returns_all_cards_with_ids():
    r = client.post("/api/workspaces",
                    json={"name": "List U", "description": ""})
    assert r.status_code == 201
    ws = r.json()["id"]
    repo = get_repository()
    saved = repo.save_flashcards(ws, None, [
        {"front": "LQ1", "back": "LA1"},
        {"front": "LQ2", "back": "LA2"},
    ])
    out = client.get(f"/api/generate/flashcards?workspace_id={ws}")
    assert out.status_code == 200
    body = out.json()
    assert body["count"] == 2
    assert {c["id"] for c in body["flashcards"]} == \
        {c["id"] for c in saved}


def test_list_unknown_workspace_404():
    r = client.get("/api/generate/flashcards?workspace_id=nope")
    assert r.status_code == 404
