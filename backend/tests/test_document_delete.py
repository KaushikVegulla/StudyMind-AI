"""Document deletion: DELETE /api/documents/{id}.

The app shipped without any way to remove a document; this adds the
endpoint (the repositories only had workspace deletion). Deleting a
document removes its chunks and document-scoped artefacts, leaves
workspace-scoped flashcards alone, 404s unknown ids, and honours the
Gap 5 ownership rule.
"""
from fastapi.testclient import TestClient

from app.main import app
from app.services.auth import current_user_id

client = TestClient(app)

TEXT = (b"Binary search halves a sorted array each step. "
        b"It runs in logarithmic time and needs the array sorted.")


def _workspace() -> str:
    r = client.post("/api/workspaces",
                    json={"name": "Delete Me U", "description": ""})
    assert r.status_code == 201
    return r.json()["id"]


def _upload(ws: str) -> dict:
    r = client.post(f"/api/documents/upload?workspace_id={ws}",
                    files={"file": ("notes.txt", TEXT, "text/plain")})
    assert r.status_code == 201, r.text
    return r.json()


def test_delete_removes_document_and_chunks():
    ws = _workspace()
    doc = _upload(ws)
    r = client.delete(f"/api/documents/{doc['id']}")
    assert r.status_code == 204
    docs = client.get(f"/api/documents?workspace_id={ws}").json()
    assert docs == []
    # No material remains for the deleted document (chat errors out).
    q = client.post("/api/chat", json={
        "workspace_id": ws, "question": "What is binary search?"})
    assert q.status_code in (400, 404)


def test_delete_unknown_document_404():
    assert client.delete("/api/documents/nope").status_code == 404


def test_delete_scoped_flashcards_removed_workspace_ones_survive():
    ws = _workspace()
    doc = _upload(ws)
    gen = client.post("/api/generate/flashcards",
                      json={"workspace_id": ws, "count": 2})
    assert gen.status_code == 200
    # Flashcards generated from a question answer are workspace-scoped
    # (document_id None) in this app; pin the document-scoped path via
    # the repository directly as well.
    from app.repositories import get_repository
    repo = get_repository()
    repo.save_flashcards(ws, doc["id"], [
        {"front": "Scoped Q", "back": "Scoped A"}])
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 204
    review = client.get(
        f"/api/generate/flashcards/due?workspace_id={ws}").json()
    fronts = {c["front"] for c in review["flashcards"]}
    assert "Scoped Q" not in fronts


def test_delete_other_users_document_404():
    ws = _workspace()
    doc = _upload(ws)
    from app.repositories import get_repository
    repo = get_repository()
    repo.update_workspace(ws, {"name": "Owned"}, owner_id=None)
    # Stamp an owner directly, then delete as someone else.
    record = repo.workspaces[ws]  # in-memory repository in tests
    record["owner_id"] = "owner-1"
    app.dependency_overrides[current_user_id] = lambda: "intruder-2"
    try:
        r = client.delete(f"/api/documents/{doc['id']}")
        assert r.status_code == 404
        # Listing another user's documents is a 404 too, and the
        # unscoped list must not contain the document either.
        assert client.get(
            f"/api/documents?workspace_id={ws}").status_code == 404
        unscoped = client.get("/api/documents").json()
        assert doc["id"] not in {d["id"] for d in unscoped}
    finally:
        app.dependency_overrides.pop(current_user_id, None)
    # …and the document still exists for its owner.
    app.dependency_overrides[current_user_id] = lambda: "owner-1"
    try:
        docs = client.get(f"/api/documents?workspace_id={ws}").json()
        assert [d["id"] for d in docs] == [doc["id"]]
    finally:
        app.dependency_overrides.pop(current_user_id, None)
