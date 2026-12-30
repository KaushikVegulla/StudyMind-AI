"""Wave 3 backend reliability: pool config, transactions, SQL
pushdown, rate-limit groups, malformed ids, cache invalidation.

Postgres SQL is pinned against the recording fake pool from
test_postgres_repository_sql; behaviour that must match on both
backends runs against the in-memory repository / API.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID
from test_postgres_repository_sql import DOCUMENT, OWNER, WORKSPACE, make_repo

from app.main import RateLimitMiddleware, app, parse_cors_origins
from app.repositories import get_repository, reset_repository
from app.repositories.memory import MemoryRepository
from app.repositories.postgres import pool_config
from app.services import rag
from app.services.rate_limit import RateLimiter

client = TestClient(app)
OTHER_USER = "99999999-9999-9999-9999-999999999999"
CHUNK = "44444444-4444-4444-4444-444444444444"


@pytest.fixture(autouse=True)
def fresh_repo():
    reset_repository()
    yield
    reset_repository()


def _workspace(name="Wave3 U") -> str:
    r = client.post("/api/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _upload(ws: str, text: bytes, filename="notes.txt") -> dict:
    r = client.post(f"/api/documents/upload?workspace_id={ws}",
                    files={"file": (filename, text, "text/plain")})
    assert r.status_code == 201, r.text
    return r.json()


# -- pool configuration -------------------------------------------------------

def test_pool_config_defaults_and_clamps(monkeypatch):
    for name in ("DB_POOL_MIN_SIZE", "DB_POOL_MAX_SIZE",
                 "DB_POOL_TIMEOUT", "DB_POOL_MAX_IDLE",
                 "DB_POOL_MAX_LIFETIME"):
        monkeypatch.delenv(name, raising=False)
    assert pool_config() == {"min_size": 1, "max_size": 5,
                             "timeout": 10.0, "max_idle": 300.0,
                             "max_lifetime": 1800.0}
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "10000")
    monkeypatch.setenv("DB_POOL_MIN_SIZE", "50")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "nan")
    monkeypatch.setenv("DB_POOL_MAX_IDLE", "soon")
    config = pool_config()
    assert config["max_size"] == 20          # clamped
    assert config["min_size"] == 10          # clamped, <= max
    assert config["timeout"] == 10.0         # non-finite -> default
    assert config["max_idle"] == 300.0       # invalid -> default
    monkeypatch.setenv("DB_POOL_MIN_SIZE", "8")
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "3")
    assert pool_config()["min_size"] == 3    # min never exceeds max


# -- Postgres SQL shape --------------------------------------------------------

def test_delete_document_atomic_with_cache_invalidation():
    repo = make_repo()
    repo._conn.fetchone_queue = [{"workspace_id": WORKSPACE}]
    assert repo.delete_document(DOCUMENT, owner_id=OWNER) is True
    sql = [s for s, _ in repo._conn.executed]
    assert "delete from documents d using workspaces w" in sql[0]
    assert "w.owner_id = %s" in sql[0]
    assert "delete from generated_items" in sql[1]
    assert "document_id is null" in sql[1]
    assert repo._conn.transactions == [("enter", None), ("exit", None)]


def test_delete_flashcard_single_atomic_statement():
    repo = make_repo()
    repo._conn.rowcount = 1
    assert repo.delete_flashcard(CHUNK, owner_id=OWNER) is True
    assert len(repo._conn.executed) == 1
    assert "delete from flashcards f using workspaces w" \
        in repo._conn.executed[0][0]


def test_save_generated_transaction_and_visibility():
    repo = make_repo()
    repo._conn.fetchone_queue = [{"id": WORKSPACE}]
    repo.save_generated(WORKSPACE, None, "summary", 5,
                        {"summary": "x"}, owner_id=OWNER)
    sql = [s for s, _ in repo._conn.executed]
    assert "select id from workspaces" in sql[0]
    assert "delete from generated_items" in sql[1]
    assert "insert into generated_items" in sql[2]
    assert repo._conn.transactions == [("enter", None), ("exit", None)]
    # Invisible workspace: no delete/insert at all.
    repo = make_repo()
    repo.save_generated(WORKSPACE, None, "summary", 5,
                        {"summary": "x"}, owner_id=OTHER_USER)
    assert len(repo._conn.executed) == 1


def test_save_flashcards_rolls_back_on_failure():
    repo = make_repo()
    repo._conn.fail_on = "insert into flashcards"
    with pytest.raises(RuntimeError):
        repo.save_flashcards(WORKSPACE, None,
                             [{"front": "q", "back": "a"}])
    assert repo._conn.transactions == [
        ("enter", None), ("exit", "RuntimeError")]


def test_search_pushdown_sql():
    repo = make_repo()
    repo.search_by_embedding([0.1] * 384, WORKSPACE, top_k=4,
                             owner_id=OWNER, searchable_only=True)
    sql, params = repo._conn.executed[0]
    assert "not exists (select 1 from chunks ch" in sql
    assert params[-1] == 4

    repo = make_repo()
    repo.search_by_keyword("binary search tree", WORKSPACE,
                           owner_id=OWNER, searchable_only=True)
    sql, params = repo._conn.executed[0]
    assert "to_tsquery('english', %s)" in sql
    assert "plainto_tsquery" not in sql
    assert "not exists (select 1 from chunks ch" in sql
    # OR-joined sanitized terms, passed as a parameter both times.
    assert params[0] == "binary | search | tree"
    assert params[2] == "binary | search | tree"


def test_batch_parent_fetch_and_no_embedding_transfer():
    repo = make_repo()
    repo.get_chunks_by_ids([CHUNK, "not-a-uuid"], owner_id=OWNER)
    sql, params = repo._conn.executed[0]
    assert "c.id = any(%s::uuid[])" in sql
    assert "null as embedding" in sql
    assert params[0] == [CHUNK]  # malformed ids filtered out

    repo = make_repo()
    repo.list_chunks(WORKSPACE, owner_id=OWNER, searchable_only=True,
                     include_embeddings=False, document_id=DOCUMENT)
    sql, params = repo._conn.executed[0]
    assert "null as embedding" in sql
    assert "not exists (select 1 from chunks ch" in sql
    assert "c.document_id = %s" in sql
    assert params == [OWNER, WORKSPACE, DOCUMENT]


def test_malformed_ids_never_reach_sql():
    repo = make_repo()
    assert repo.get_workspace("abc", owner_id=OWNER) is None
    assert repo.update_workspace("abc", {"name": "x"},
                                 owner_id=OWNER) is None
    assert repo.delete_workspace("abc", owner_id=OWNER) is False
    assert repo.get_document("abc", owner_id=OWNER) is None
    assert repo.delete_document("abc", owner_id=OWNER) is False
    assert repo.list_documents("abc", owner_id=OWNER) == []
    assert repo.list_chunks("abc", owner_id=OWNER) == []
    assert repo.get_chunk("abc", owner_id=OWNER) is None
    assert repo.search_by_embedding([0.1], "abc",
                                    owner_id=OWNER) == []
    assert repo.search_by_keyword("q", "abc", owner_id=OWNER) == []
    assert repo.get_flashcard("abc", owner_id=OWNER) is None
    assert repo.delete_flashcard("abc", owner_id=OWNER) is False
    assert repo.get_generated("abc", None, "summary", 5,
                              owner_id=OWNER) is None
    assert repo.get_generated(WORKSPACE, "abc", "summary", 5,
                              owner_id=OWNER) is None
    assert repo.invalidate_generated("abc", owner_id=OWNER) == 0
    # Not one statement ran: no uuid cast can 500.
    assert repo._conn.executed == []


def test_ready_flip_invalidates_workspace_cache():
    repo = make_repo()
    from datetime import datetime, timezone
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    repo._conn.fetchone_queue = [{
        "id": DOCUMENT, "workspace_id": WORKSPACE, "filename": "n.txt",
        "pages": 1, "extractor": "text", "pages_needing_ocr": 0,
        "status": "ready", "error": None, "warning": None,
        "processing_started_at": now, "created_at": now,
        "chunk_count": 1}]
    repo.update_document_status(DOCUMENT, "ready")
    sql = [s for s, _ in repo._conn.executed]
    assert "update documents set status" in sql[0]
    assert "delete from generated_items" in sql[1]
    assert repo._conn.transactions == [("enter", None), ("exit", None)]


# -- cache invalidation behaviour (memory/API) --------------------------------

def test_upload_and_delete_invalidate_workspace_cache():
    ws = _workspace()
    _upload(ws, b"Binary search halves a sorted array each step. "
                b"It needs the array sorted to work correctly.")
    first = client.post("/api/generate/summary",
                        json={"workspace_id": ws, "count": 5})
    assert first.status_code == 200 and first.json()["cached"] is False
    again = client.post("/api/generate/summary",
                        json={"workspace_id": ws, "count": 5})
    assert again.json()["cached"] is True
    # New material: the cached summary no longer describes the
    # workspace, so the next generation must not serve it.
    doc2 = _upload(ws, b"Quicksort partitions around a pivot element. "
                       b"Average case performance is n log n overall.",
                   filename="more.txt")
    after_upload = client.post("/api/generate/summary",
                               json={"workspace_id": ws, "count": 5})
    assert after_upload.json()["cached"] is False
    cached = client.post("/api/generate/summary",
                         json={"workspace_id": ws, "count": 5})
    assert cached.json()["cached"] is True
    # Deleting material invalidates again.
    assert client.delete(f"/api/documents/{doc2['id']}").status_code == 204
    after_delete = client.post("/api/generate/summary",
                               json={"workspace_id": ws, "count": 5})
    assert after_delete.json()["cached"] is False


def test_invalidate_generated_owner_scoped():
    repo = MemoryRepository()
    ws = repo.create_workspace("S", "", owner_id=TEST_USER_ID)
    repo.save_generated(ws["id"], None, "summary", 5, {"summary": "x"},
                        owner_id=TEST_USER_ID)
    assert repo.invalidate_generated(ws["id"], owner_id=OTHER_USER) == 0
    assert repo.invalidate_generated(ws["id"], owner_id=None) == 0
    assert repo.get_generated(ws["id"], None, "summary", 5,
                              owner_id=TEST_USER_ID) is not None
    assert repo.invalidate_generated(ws["id"],
                                     owner_id=TEST_USER_ID) == 1
    assert repo.get_generated(ws["id"], None, "summary", 5,
                              owner_id=TEST_USER_ID) is None


def test_latest_generated_tracks_recency_on_resave():
    repo = MemoryRepository()
    ws = repo.create_workspace("S", "", owner_id=TEST_USER_ID)
    repo.save_generated(ws["id"], None, "summary", 5,
                        {"summary": "old"}, owner_id=TEST_USER_ID)
    repo.save_generated(ws["id"], None, "summary", 3,
                        {"summary": "other"}, owner_id=TEST_USER_ID)
    repo.save_generated(ws["id"], None, "summary", 5,
                        {"summary": "new"}, owner_id=TEST_USER_ID)
    latest = repo.latest_generated(ws["id"], "summary",
                                   owner_id=TEST_USER_ID)
    assert latest["summary"] == "new"


# -- malformed ids / PATCH at the API ------------------------------------------

def test_malformed_ids_are_404_not_500():
    ws = _workspace()
    assert client.get("/api/workspaces/abc").status_code == 404
    assert client.patch("/api/workspaces/abc",
                        json={"name": "x"}).status_code == 404
    assert client.delete("/api/workspaces/abc").status_code == 404
    assert client.get("/api/documents?workspace_id=abc").status_code == 404
    assert client.delete("/api/documents/abc").status_code == 404
    assert client.post("/api/documents/abc/retry-embeddings").status_code == 404
    assert client.post("/api/chat/ask", json={
        "question": "hi", "workspace_id": "abc"}).status_code == 404
    assert client.post("/api/generate/summary", json={
        "workspace_id": "abc"}).status_code == 404
    assert client.post("/api/generate/flashcards/review", json={
        "flashcard_id": "abc", "grade": 3}).status_code == 404
    assert client.delete("/api/generate/flashcards/abc").status_code == 404
    assert client.get("/api/analytics/overview?workspace_id=abc").status_code == 404
    assert client.get(
        "/api/export/audio-overview?workspace_id=abc").status_code == 404
    assert client.post("/api/documents/upload?workspace_id=abc",
                       files={"file": ("n.txt", b"hello world text",
                                       "text/plain")}).status_code == 404
    assert ws  # workspace itself unaffected


def test_patch_null_and_blank_are_422():
    ws = _workspace()
    assert client.patch(f"/api/workspaces/{ws}",
                        json={"name": None}).status_code == 422
    assert client.patch(f"/api/workspaces/{ws}",
                        json={"description": None}).status_code == 422
    assert client.patch(f"/api/workspaces/{ws}",
                        json={"name": "   "}).status_code == 422
    assert client.post("/api/workspaces",
                       json={"name": "  "}).status_code == 422
    # exam_date null still clears (the one allowed null).
    r = client.patch(f"/api/workspaces/{ws}",
                     json={"exam_date": "2027-01-15"})
    assert r.status_code == 200 and r.json()["exam_date"] == "2027-01-15"
    r = client.patch(f"/api/workspaces/{ws}", json={"exam_date": None})
    assert r.status_code == 200 and r.json()["exam_date"] is None


# -- rate limiting --------------------------------------------------------------

def _limited_app(limit=2):
    small = FastAPI()
    small.add_middleware(RateLimitMiddleware, limiter=RateLimiter(limit))

    @small.post("/api/documents/upload")
    def upload():
        return {"ok": True}

    @small.get("/api/documents")
    def docs():
        return {"ok": True}

    @small.get("/api/export/audio-overview")
    def audio():
        return {"ok": True}

    @small.post("/api/documents/{doc}/retry-embeddings")
    def retry(doc: str):
        return {"ok": True}

    @small.post("/api/chat/ask")
    def ask():
        return {"ok": True}

    return TestClient(small)


def test_rate_limit_upload_audio_retry_groups():
    limited = _limited_app(2)
    for _ in range(2):
        assert limited.post("/api/documents/upload").status_code == 200
    r = limited.post("/api/documents/upload")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    # Document reads are not limited.
    for _ in range(4):
        assert limited.get("/api/documents").status_code == 200
    # Audio export has its own bucket, then trips.
    for _ in range(2):
        assert limited.get("/api/export/audio-overview").status_code == 200
    assert limited.get("/api/export/audio-overview").status_code == 429
    # Retry-embeddings shares the upload group (already exhausted).
    assert limited.post(
        "/api/documents/x/retry-embeddings").status_code == 429
    # Chat is a separate group: uploads did not starve it.
    assert limited.post("/api/chat/ask").status_code == 200


def test_rate_limit_per_user_identity(monkeypatch):
    # Identity is the verified JWT sub, not the raw token: a
    # refreshed token for the same user keeps the same bucket,
    # and unverifiable headers fall back to the IP bucket instead
    # of minting a fresh bucket per forged token.
    import app.main as main_module

    subs = {"token-a1": "user-a", "token-a2": "user-a",
            "token-b": "user-b"}
    monkeypatch.setattr(main_module, "verify_access_token",
                        lambda token: subs.get(token))
    limited = _limited_app(1)
    a1 = {"Authorization": "Bearer token-a1"}
    a2 = {"Authorization": "Bearer token-a2"}  # refreshed token
    b = {"Authorization": "Bearer token-b"}
    assert limited.post("/api/chat/ask", headers=a1).status_code == 200
    assert limited.post("/api/chat/ask", headers=a2).status_code == 429
    # A different verified user has their own bucket.
    assert limited.post("/api/chat/ask", headers=b).status_code == 200
    # Forged/rotating tokens share the anonymous IP bucket.
    forged1 = {"Authorization": "Bearer forged-1"}
    forged2 = {"Authorization": "Bearer forged-2"}
    assert limited.post("/api/chat/ask", headers=forged1).status_code == 200
    assert limited.post("/api/chat/ask", headers=forged2).status_code == 429
    assert limited.post("/api/chat/ask").status_code == 429


def test_rate_limiter_buckets_bounded():
    clock = {"t": 0.0}
    limiter = RateLimiter(1, now=lambda: clock["t"])
    limiter.MAX_BUCKETS = 3
    for i in range(3):
        assert limiter.allow(f"k{i}")
    clock["t"] += 120  # all buckets refill to full (idle)
    assert limiter.allow("new-key")
    assert len(limiter._buckets) <= 3


def test_rate_limiter_hard_cap_under_key_rotation_burst():
    # No bucket is idle (each key spends its only token), so idle
    # eviction frees nothing: the cap must still hold via LRU
    # eviction, bounding memory under rotating keys.
    clock = {"t": 0.0}
    limiter = RateLimiter(1, now=lambda: clock["t"])
    limiter.MAX_BUCKETS = 3
    for i in range(50):
        assert limiter.allow(f"rotating-{i}")
        assert len(limiter._buckets) <= 3
    # Least-recently-used goes first: touching a bucket protects
    # it while the oldest untouched bucket is evicted.
    limiter2 = RateLimiter(60, now=lambda: clock["t"])
    limiter2.MAX_BUCKETS = 3
    for key in ("a", "b", "c"):
        assert limiter2.allow(key)
    assert limiter2.allow("a")  # a is now most-recently used
    assert limiter2.allow("d")  # evicts b, the LRU bucket
    assert set(limiter2._buckets) == {"a", "c", "d"}


def test_cors_origins_parsing():
    assert parse_cors_origins(
        " https://a.example ,https://b.example, https://a.example ,") == \
        ["https://a.example", "https://b.example"]
    assert parse_cors_origins("") == ["http://localhost:5173"]
    assert parse_cors_origins(None) == ["http://localhost:5173"]


# -- health degraded -------------------------------------------------------------

def test_health_degraded_when_database_down(monkeypatch):
    import app.main as main_module

    class DownRepo:
        name = "postgres"

        def counts(self, owner_id=None):
            raise RuntimeError("connection refused")

        def close(self):
            pass

    monkeypatch.setattr(main_module, "get_repository", lambda: DownRepo())
    r = client.get("/health")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["persistence"] == "postgres"
    assert "connection refused" not in r.text  # no internal detail


# -- retrieval without full scans -------------------------------------------------

def test_retrieve_never_scans_all_chunks():
    repo = MemoryRepository()
    ws = repo.create_workspace("ML", "", owner_id=TEST_USER_ID)
    repo.create_document(ws["id"], "notes.txt", 1, [
        {"ref": "p1", "page": 1, "index": 0,
         "text": "Machine learning learns patterns from data. "
                 "Models improve with more examples over time.",
         "embedding": None},
        {"ref": "c1", "parent_ref": "p1", "page": 1, "index": 0,
         "text": "Machine learning learns patterns from data.",
         "embedding": None},
    ])
    calls = {"list_chunks": 0, "batch": 0}
    real_list = repo.list_chunks
    real_batch = repo.get_chunks_by_ids

    def counting_list(*args, **kwargs):
        # The memory backend scans its own dicts internally; what
        # Wave 3 removed is rag.py loading every chunk per question
        # (on Postgres that was a full table transfer). Count only
        # calls originating in rag itself.
        import inspect
        caller = inspect.stack()[1]
        if caller.filename.endswith("services/rag.py"):
            calls["list_chunks"] += 1
        return real_list(*args, **kwargs)

    def counting_batch(*args, **kwargs):
        calls["batch"] += 1
        return real_batch(*args, **kwargs)

    repo.list_chunks = counting_list
    repo.get_chunks_by_ids = counting_batch
    chunks, mode = rag.retrieve(
        "What does machine learning learn?", ws["id"], repo,
        owner_id=TEST_USER_ID)
    assert chunks and mode == "keyword"
    # Parent filtering happened in the repository search; parents
    # came back in one batch fetch with full context text.
    assert calls["list_chunks"] == 0
    assert calls["batch"] == 1
    assert "Models improve" in chunks[0]["context_text"]
