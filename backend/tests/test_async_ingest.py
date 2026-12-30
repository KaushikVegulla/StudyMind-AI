"""Async ingestion: large documents return before embedding.

A 259 KB DOCX (~184 searchable chunks) embedded inside the upload
request timed out / OOM-killed the free-tier instance. Above the
searchable-chunk threshold the document is stored "processing"
with chunks unembedded, the upload returns 201 immediately, and a
background job embeds in batches and flips it to "ready" (or
"failed" with a readable error). Pending/failed chunks are
invisible to chat, generation, counts, analytics and export until
ready; the owner still sees the document itself in listings.

The background job is captured through the documents router's
``_submit_ingest`` indirection and run by hand, so these tests are
deterministic and never wait on a thread.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository, reset_repository
from app.routers import documents as documents_router
from app.services import embeddings, link_ingest, llm
from app.services.auth import current_user_id

client = TestClient(app)
OTHER_USER_ID = "22222222-2222-2222-2222-222222222222"

LARGE_TEXT = " ".join(
    f"Photosynthesis step {i} in chloroplasts converts sunlight "
    f"energy into glucose molecule number {i} for the growing "
    f"plant cell during daylight hours."
    for i in range(80))
SMALL_TEXT = (
    "Photosynthesis is the process by which green plants convert "
    "sunlight, water and carbon dioxide into oxygen and glucose "
    "inside chloroplasts.")


@pytest.fixture
def async_env(monkeypatch):
    """Fresh repository, fake embeddings, captured background jobs,
    and no LLM (chat/generation stay extractive and offline)."""
    reset_repository()
    captured = []
    embed_calls = []

    def fake_embed_texts(texts):
        embed_calls.append(list(texts))
        return [[1.0] + [0.0] * 383 for _ in texts]

    monkeypatch.setattr(embeddings, "embeddings_available", lambda: True)
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(
        documents_router, "_submit_ingest",
        lambda fn, *args: captured.append((fn, args)))
    monkeypatch.setattr(llm, "configured_provider", lambda: None)
    yield captured, embed_calls
    reset_repository()


def _workspace(name="Async Ingest"):
    r = client.post("/api/workspaces",
                    json={"name": name, "description": ""})
    assert r.status_code in (200, 201)
    return r.json()


def _upload(ws_id, filename, text):
    return client.post(
        "/api/documents/upload", params={"workspace_id": ws_id},
        files={"file": (filename, text.encode(), "text/plain")})


def _list_documents(ws_id):
    r = client.get("/api/documents", params={"workspace_id": ws_id})
    assert r.status_code == 200
    return r.json()


def _ask(ws_id, question="What is photosynthesis in chloroplasts?"):
    r = client.post("/api/chat/ask",
                    json={"question": question, "workspace_id": ws_id})
    assert r.status_code == 200
    return r.json()


def _run_captured(captured):
    assert len(captured) == 1
    fn, args = captured.pop()
    fn(*args)


def test_large_document_returns_processing_then_becomes_ready(async_env):
    captured, embed_calls = async_env
    ws = _workspace()
    r = _upload(ws["id"], "large.txt", LARGE_TEXT)
    assert r.status_code == 201
    body = r.json()
    # Returned immediately, before any embedding happened, with the
    # real counts.
    assert body["status"] == "processing"
    assert body["error"] is None
    assert body["warning"] is None
    assert body["created_at"]
    assert body["pages"] == 1
    assert body["chunk_count"] > documents_router. \
        ASYNC_INGEST_SEARCHABLE_THRESHOLD
    assert embed_calls == []
    assert len(captured) == 1

    # Listed for the owner with its status...
    listed = _list_documents(ws["id"])
    assert [d["id"] for d in listed] == [body["id"]]
    assert listed[0]["status"] == "processing"
    assert listed[0]["chunk_count"] == body["chunk_count"]

    # ...but its chunks are invisible everywhere until ready.
    repo = get_repository()
    assert repo.list_chunks(ws["id"], owner_id=TEST_USER_ID) == []
    assert repo.search_by_keyword(
        "photosynthesis", ws["id"], owner_id=TEST_USER_ID) == []
    assert repo.search_by_embedding(
        [1.0] + [0.0] * 383, ws["id"], owner_id=TEST_USER_ID) == []
    assert repo.counts(owner_id=TEST_USER_ID) == {
        "workspaces": 1, "documents": 0, "chunks": 0}
    assert _ask(ws["id"])["mode"] == "no_match"
    overview = client.get(
        "/api/analytics/overview",
        params={"workspace_id": ws["id"]}).json()
    assert overview["totals"]["documents"] == 0
    assert overview["totals"]["chunks"] == 0
    pack = client.get("/api/export/study-pack",
                      params={"workspace_id": ws["id"]})
    assert "large.txt" not in pack.text

    # Generation says why, for this document and for the workspace.
    for payload in ({"workspace_id": ws["id"],
                     "document_id": body["id"]},
                    {"workspace_id": ws["id"]}):
        gen = client.post("/api/generate/summary", json=payload)
        assert gen.status_code == 400
        assert "still processing" in gen.json()["detail"]

    # Run the background job: batched embedding, then ready.
    _run_captured(captured)
    assert embed_calls and all(
        len(call) <= documents_router.INGEST_EMBED_BATCH_SIZE
        for call in embed_calls)
    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert listed[0]["error"] is None

    chunks = repo.list_chunks(ws["id"], owner_id=TEST_USER_ID)
    assert len(chunks) == body["chunk_count"]
    stored = repo.get_document_chunks(body["id"])
    searchable = [c for c in stored if c.get("parent_id")]
    assert searchable and all(c["embedding"] for c in searchable)
    assert repo.counts(owner_id=TEST_USER_ID)["documents"] == 1

    chat = _ask(ws["id"])
    assert chat["mode"] != "no_match"
    assert chat["citations"]
    assert chat["citations"][0]["document"] == "large.txt"
    gen = client.post("/api/generate/summary",
                      json={"workspace_id": ws["id"],
                            "document_id": body["id"]})
    assert gen.status_code == 200


def test_background_job_failure_marks_failed_with_readable_error(
        async_env, monkeypatch):
    captured, _ = async_env
    ws = _workspace("Async Failure")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "processing"

    def boom(texts):
        raise ValueError("secret internal detail")

    monkeypatch.setattr(embeddings, "embed_texts", boom)
    _run_captured(captured)

    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "failed"
    assert listed[0]["error"]
    assert "secret internal detail" not in listed[0]["error"]
    repo = get_repository()
    assert repo.list_chunks(ws["id"], owner_id=TEST_USER_ID) == []
    assert repo.counts(owner_id=TEST_USER_ID)["documents"] == 0
    assert _ask(ws["id"])["mode"] == "no_match"
    gen = client.post("/api/generate/summary",
                      json={"workspace_id": ws["id"],
                            "document_id": body["id"]})
    assert gen.status_code == 400
    assert "failed to process" in gen.json()["detail"]


def test_embedding_runtime_error_falls_back_to_keyword_ready(
        async_env, monkeypatch):
    captured, _ = async_env
    ws = _workspace("Async Fallback")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "processing"

    def unavailable(texts):
        raise RuntimeError("no embeddings runtime installed")

    monkeypatch.setattr(embeddings, "embed_texts", unavailable)
    _run_captured(captured)

    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert "keyword fallback" in listed[0]["warning"]
    # Keyword retrieval works on the ready document.
    assert _ask(ws["id"])["citations"]


def test_small_document_stays_synchronous(async_env):
    captured, embed_calls = async_env
    ws = _workspace("Async Small")
    r = _upload(ws["id"], "small.txt", SMALL_TEXT)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "ready"
    assert body["error"] is None
    assert body["warning"] is None
    assert captured == []
    assert embed_calls  # embedded inside the request, as before
    assert _ask(ws["id"])["citations"]


def test_large_document_without_embeddings_stays_synchronous(
        async_env, monkeypatch):
    captured, _ = async_env
    monkeypatch.setattr(embeddings, "embeddings_available",
                        lambda: False)
    ws = _workspace("Async No Embeddings")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "ready"
    assert captured == []
    assert _ask(ws["id"])["citations"]


def test_large_link_ingest_also_goes_async(async_env, monkeypatch):
    captured, _ = async_env
    ws = _workspace("Async Link")
    monkeypatch.setattr(link_ingest, "ingest_url", lambda url: {
        "title": "Big Page", "source_url": url,
        "pages": [{"page": 1, "text": LARGE_TEXT}],
        "extractor": "link"})
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws["id"],
                          "url": "https://example.com/big"})
    assert r.status_code == 201
    assert r.json()["status"] == "processing"
    assert len(captured) == 1
    _run_captured(captured)
    assert _list_documents(ws["id"])[0]["status"] == "ready"


def test_stale_processing_document_is_marked_failed_on_list(async_env):
    ws = _workspace("Async Stale")
    repo = get_repository()
    doc = repo.create_document(
        ws["id"], "stuck.txt", 1,
        [{"page": 1, "index": 0, "text": SMALL_TEXT,
          "embedding": None}],
        status="processing")
    # Simulate a process restart mid-ingest 21 minutes ago, on a
    # row predating processing_started_at (sweep falls back to
    # created_at).
    repo.documents[doc["id"]]["created_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=21)).isoformat()
    del repo.documents[doc["id"]]["processing_started_at"]

    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "failed"
    assert "interrupted" in listed[0]["error"]
    assert repo.list_chunks(ws["id"], owner_id=TEST_USER_ID) == []


def test_other_owner_cannot_see_pending_document(async_env):
    ws = _workspace("Async Owner")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "processing"

    app.dependency_overrides[current_user_id] = lambda: OTHER_USER_ID
    try:
        scoped = client.get("/api/documents",
                            params={"workspace_id": ws["id"]})
        assert scoped.status_code == 404
        unscoped = client.get("/api/documents")
        assert unscoped.status_code == 200
        assert body["id"] not in [d["id"] for d in unscoped.json()]
    finally:
        app.dependency_overrides[current_user_id] = \
            lambda: TEST_USER_ID


def test_gemini_embedder_uses_quota_safe_batches(
        async_env, monkeypatch):
    captured, embed_calls = async_env
    monkeypatch.setattr(embeddings, "active_embedder_name",
                        lambda: "gemini")
    ws = _workspace("Async Gemini Batch")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "processing"
    _run_captured(captured)
    # 99 searchable chunks in quota-safe 20-text hosted batches:
    # Gemini meters per text, so 100-text batches 429 on batch 2.
    assert [len(call) for call in embed_calls] == [20, 20, 20, 20, 19]
    assert _list_documents(ws["id"])[0]["status"] == "ready"


def test_mid_loop_runtime_error_preserves_partial_embeddings(
        async_env, monkeypatch):
    captured, _ = async_env
    ws = _workspace("Async Partial")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    calls = {"n": 0}

    def fail_second_batch(texts):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("embeddings went away mid-document")
        return [[1.0] + [0.0] * 383 for _ in texts]

    monkeypatch.setattr(embeddings, "embed_texts", fail_second_batch)
    _run_captured(captured)

    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert "incomplete" in listed[0]["warning"]
    assert "keyword fallback" in listed[0]["warning"]
    # First batch's vectors survive; counts tell the truth and a
    # later retry only needs the missing remainder.
    stored = get_repository().get_document_chunks(body["id"])
    kept = [c for c in stored if c.get("parent_id")
            and c["embedding"]]
    assert kept
    assert listed[0]["embedded_chunks"] == len(kept)
    assert listed[0]["embedded_chunks"] < \
        listed[0]["searchable_chunks"]
    assert _ask(ws["id"])["citations"]  # retrieval still works


def test_late_job_does_not_resurrect_stale_failed_document(async_env):
    ws = _workspace("Async No Resurrect")
    repo = get_repository()
    doc = repo.create_document(
        ws["id"], "stuck.txt", 1,
        [{"page": 1, "index": 0, "text": SMALL_TEXT,
          "embedding": None}],
        status="processing")
    repo.documents[doc["id"]]["created_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=21)).isoformat()
    repo.documents[doc["id"]]["processing_started_at"] = (
        repo.documents[doc["id"]]["created_at"])
    assert _list_documents(ws["id"])[0]["status"] == "failed"

    # The supposedly-dead job finally finishes: guarded transition
    # must leave the stale-failed document failed.
    documents_router._finish_ingest(
        repo, doc["id"], ws["name"], "stuck.txt", None)
    assert _list_documents(ws["id"])[0]["status"] == "failed"
    assert repo.update_document_status(doc["id"], "ready") is None


def test_background_failure_is_logged_and_status_write_guarded(
        async_env, monkeypatch, caplog):
    captured, _ = async_env
    ws = _workspace("Async Guarded")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    assert body["status"] == "processing"

    def boom(texts):
        raise ValueError("secret internal detail")

    monkeypatch.setattr(embeddings, "embed_texts", boom)
    repo = get_repository()

    def broken_status_write(*args, **kwargs):
        raise ConnectionError("database down")

    monkeypatch.setattr(repo, "update_document_status",
                        broken_status_write)
    # Neither the ingest failure nor the failed status write may
    # escape the background job; both are logged with tracebacks.
    with caplog.at_level("ERROR"):
        _run_captured(captured)
    assert "Background ingest failed" in caplog.text
    assert "Could not mark document" in caplog.text
    assert "secret internal detail" in caplog.text  # log only


def test_retry_embeddings_recovers_keyword_fallback_document(
        async_env, monkeypatch):
    captured, embed_calls = async_env
    ws = _workspace("Retry Embeddings")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()

    def quota(texts):
        raise embeddings.EmbeddingError("quota", 429)

    monkeypatch.setattr(embeddings, "embed_texts", quota)
    _run_captured(captured)
    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert "rate limit" in listed[0]["warning"]
    assert "keyword fallback" in listed[0]["warning"]

    # Another owner cannot see or retry it.
    app.dependency_overrides[current_user_id] = lambda: OTHER_USER_ID
    try:
        r = client.post(
            f"/api/documents/{body['id']}/retry-embeddings")
        assert r.status_code == 404
    finally:
        app.dependency_overrides[current_user_id] = \
            lambda: TEST_USER_ID

    def fake_embed_texts(texts):
        embed_calls.append(list(texts))
        return [[1.0] + [0.0] * 383 for _ in texts]

    monkeypatch.setattr(embeddings, "embed_texts", fake_embed_texts)
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 200
    assert r.json()["status"] == "processing"
    # Second retry while processing is a clean conflict.
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 409

    _run_captured(captured)
    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert not listed[0]["warning"]
    stored = get_repository().get_document_chunks(body["id"])
    searchable = [c for c in stored if c.get("parent_id")]
    assert searchable and all(c["embedding"] for c in searchable)
    # Already embedded: nothing to retry.
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 409


def test_retry_of_stale_failed_document_gets_fresh_window(
        async_env):
    # Regression: the stale sweep used to key off created_at, so
    # retrying a document created >20 minutes ago flipped it to
    # processing and the very next listing swept it straight back
    # to failed before the background job could run.
    captured, _ = async_env
    ws = _workspace("Retry Stale Failed")
    repo = get_repository()
    doc = repo.create_document(
        ws["id"], "stuck.txt", 1,
        [{"page": 1, "index": 0, "text": SMALL_TEXT,
          "embedding": None}],
        status="processing")
    old = (datetime.now(timezone.utc)
           - timedelta(minutes=21)).isoformat()
    repo.documents[doc["id"]]["created_at"] = old
    repo.documents[doc["id"]]["processing_started_at"] = old
    assert _list_documents(ws["id"])[0]["status"] == "failed"

    r = client.post(f"/api/documents/{doc['id']}/retry-embeddings")
    assert r.status_code == 200
    assert r.json()["status"] == "processing"
    assert r.json()["processing_started_at"] > old
    # Listing (which runs the stale sweep) must not re-fail it:
    # the attempt clock restarted at the retry claim.
    assert _list_documents(ws["id"])[0]["status"] == "processing"

    _run_captured(captured)
    assert _list_documents(ws["id"])[0]["status"] == "ready"


def test_runtime_error_preserves_prior_partial_embeddings(
        async_env, monkeypatch):
    # A crashed earlier run persisted embeddings for some chunks;
    # this attempt fails on its first batch. Good vectors are
    # preserved (destroying them makes search worse) and the
    # warning says exactly how incomplete embeddings are.
    captured, _ = async_env
    ws = _workspace("Async Prior Partial")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    repo = get_repository()
    stored = repo.get_document_chunks(body["id"])
    searchable = [c for c in stored if c.get("parent_id")]
    assert len(searchable) > 10
    repo.set_chunk_embeddings(
        [(c["id"], [1.0] + [0.0] * 383) for c in searchable[:10]])

    def boom(texts):
        raise RuntimeError("embeddings went away immediately")

    monkeypatch.setattr(embeddings, "embed_texts", boom)
    _run_captured(captured)

    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert "incomplete" in listed[0]["warning"]
    assert f"10 of {len(searchable)}" in listed[0]["warning"]
    assert listed[0]["embedded_chunks"] == 10
    assert listed[0]["searchable_chunks"] == len(searchable)
    stored = repo.get_document_chunks(body["id"])
    kept = [c for c in stored if c.get("parent_id")
            and c["embedding"]]
    assert len(kept) == 10


def test_retry_partial_embeds_only_missing_chunks(
        async_env, monkeypatch):
    captured, embed_calls = async_env
    ws = _workspace("Retry Partial")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    _run_captured(captured)  # fully embedded
    repo = get_repository()
    stored = repo.get_document_chunks(body["id"])
    searchable = [c for c in stored if c.get("parent_id")]
    # Simulate a partial document with the old-format warning.
    repo.set_chunk_embeddings(
        [(c["id"], None) for c in searchable[:5]])
    repo.documents[body["id"]]["warning"] = (
        "Embeddings could not be created for this document, so "
        "search will use keyword fallback instead of vector "
        "search.")
    embed_calls.clear()
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 200
    _run_captured(captured)
    # Quota spent only on the 5 missing chunks.
    assert sum(len(c) for c in embed_calls) == 5
    listed = _list_documents(ws["id"])
    assert listed[0]["status"] == "ready"
    assert not listed[0]["warning"]
    assert listed[0]["embedded_chunks"] == \
        listed[0]["searchable_chunks"] == len(searchable)


def test_retry_fully_embedded_stale_warning_self_heals(async_env):
    # Live bug 30 Dec: fully embedded document kept the
    # old-format keyword-fallback warning (the strip regex only
    # knew the labelled format) and retry 409'd forever.
    captured, _ = async_env
    ws = _workspace("Retry Stale Warning")
    body = _upload(ws["id"], "large.txt", LARGE_TEXT).json()
    _run_captured(captured)
    repo = get_repository()
    repo.documents[body["id"]]["warning"] = (
        "Embeddings could not be created for this document, so "
        "search will use keyword fallback instead of vector "
        "search.")
    # Other owner still cannot touch it.
    app.dependency_overrides[current_user_id] = lambda: OTHER_USER_ID
    try:
        r = client.post(
            f"/api/documents/{body['id']}/retry-embeddings")
        assert r.status_code == 404
    finally:
        app.dependency_overrides[current_user_id] = \
            lambda: TEST_USER_ID
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"
    assert not r.json()["warning"]
    assert captured == []  # healed without re-embedding
    listed = _list_documents(ws["id"])
    assert not listed[0]["warning"]
    assert listed[0]["embedded_chunks"] == \
        listed[0]["searchable_chunks"] > 0
    # Now truly fully embedded with no warning: clean 409.
    r = client.post(f"/api/documents/{body['id']}/retry-embeddings")
    assert r.status_code == 409
