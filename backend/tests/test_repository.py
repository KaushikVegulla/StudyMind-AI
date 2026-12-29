import os
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest

from app.repositories.memory import MemoryRepository
from conftest import TEST_USER_ID


def make_repo():
    """A repository with one workspace owned by the test user.

    Nothing is seeded: a fresh repository is empty until a
    signed-in user creates a subject.
    """
    repo = MemoryRepository()
    repo.create_workspace("Test Subject", "repository tests",
                          owner_id=TEST_USER_ID)
    return repo


def test_fresh_repository_is_empty_and_never_seeds():
    repo = MemoryRepository()
    assert repo.list_workspaces(owner_id=TEST_USER_ID) == []
    assert repo.list_workspaces() == []
    assert repo.counts(owner_id=TEST_USER_ID) == {
        "workspaces": 0, "documents": 0, "chunks": 0}
    assert not hasattr(repo, "seed_if_empty")


def test_unowned_rows_are_visible_to_nobody():
    repo = MemoryRepository()
    legacy = repo.create_workspace("Legacy Row", "pre-accounts")
    assert legacy["owner_id"] is None
    assert repo.list_workspaces() == []
    assert repo.list_workspaces(owner_id=TEST_USER_ID) == []
    assert repo.get_workspace(legacy["id"]) is None
    assert repo.get_workspace(legacy["id"],
                              owner_id=TEST_USER_ID) is None
    assert repo.counts() == {"workspaces": 0, "documents": 0,
                             "chunks": 0}


def test_document_and_chunks_roundtrip():
    repo = make_repo()
    ws = repo.list_workspaces(owner_id=TEST_USER_ID)[0]
    doc = repo.create_document(ws["id"], "notes.pdf", 2, [
        {"page": 1, "index": 0, "text": "A B-tree keeps data sorted.",
         "embedding": [1.0, 0.0, 0.0]},
        {"page": 2, "index": 0, "text": "Hashing maps keys to buckets.",
         "embedding": [0.0, 1.0, 0.0]},
    ])
    assert doc["chunk_count"] == 2
    chunks = repo.list_chunks(ws["id"], owner_id=TEST_USER_ID)
    assert len(chunks) == 2
    assert chunks[0]["filename"] == "notes.pdf"
    # Anonymous and other users see none of it.
    assert repo.list_chunks(ws["id"]) == []
    assert repo.list_chunks(
        ws["id"], owner_id="22222222-2222-2222-2222-222222222222") == []


def test_vector_search_ranks_nearest_first():
    repo = make_repo()
    ws = repo.list_workspaces(owner_id=TEST_USER_ID)[0]
    repo.create_document(ws["id"], "notes.pdf", 2, [
        {"page": 1, "index": 0, "text": "tree chunk",
         "embedding": [1.0, 0.0, 0.0]},
        {"page": 2, "index": 0, "text": "hash chunk",
         "embedding": [0.0, 1.0, 0.0]},
    ])
    hits = repo.search_by_embedding([0.9, 0.1, 0.0], ws["id"], top_k=1,
                                    owner_id=TEST_USER_ID)
    assert hits[0]["text"] == "tree chunk"
    assert repo.search_by_embedding([0.9, 0.1, 0.0], ws["id"],
                                    top_k=1) == []


def test_delete_workspace_cascades():
    repo = make_repo()
    ws = repo.create_workspace("Temp", "", owner_id=TEST_USER_ID)
    repo.create_document(ws["id"], "t.pdf", 1, [
        {"page": 1, "index": 0, "text": "x", "embedding": None},
    ])
    assert repo.delete_workspace(ws["id"],
                                 owner_id=TEST_USER_ID) is True
    assert repo.list_chunks(ws["id"], owner_id=TEST_USER_ID) == []
    assert repo.delete_workspace(ws["id"],
                                 owner_id=TEST_USER_ID) is False


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"),
                    reason="TEST_DATABASE_URL not set - Postgres test skipped")
def test_postgres_repository_roundtrip():
    from app.repositories.postgres import PostgresRepository

    repo = PostgresRepository(os.environ["TEST_DATABASE_URL"])
    assert not hasattr(repo, "seed_if_empty")
    ws = repo.create_workspace("PgTest", "roundtrip",
                               owner_id=TEST_USER_ID)
    try:
        doc = repo.create_document(ws["id"], "pg.pdf", 1, [
            {"page": 1, "index": 0, "text": "pgvector chunk",
             "embedding": [0.1] * 384},
        ])
        assert doc["chunk_count"] == 1
        hits = repo.search_by_embedding([0.1] * 384, ws["id"], top_k=1,
                                        owner_id=TEST_USER_ID)
        assert hits and hits[0]["text"] == "pgvector chunk"
        assert repo.search_by_embedding([0.1] * 384, ws["id"],
                                        top_k=1) == []
        assert repo.list_workspaces() == []
    finally:
        repo.delete_workspace(ws["id"], owner_id=TEST_USER_ID)
