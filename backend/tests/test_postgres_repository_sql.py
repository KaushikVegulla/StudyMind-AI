"""PostgresRepository SQL shape, via a fake connection.

The live Postgres round-trip test only runs with TEST_DATABASE_URL,
so the SQL this branch added — batched document creation, the
stale-processing sweep, guarded status transitions, batched
embedding writes — is pinned here against a recording fake
connection: statement order, parameters, transaction boundaries
and parent-before-child ordering, with no database.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app.repositories.postgres import (STALE_PROCESSING_ERROR,
                                       PostgresRepository)

OWNER = "11111111-1111-1111-1111-111111111111"
WORKSPACE = "22222222-2222-2222-2222-222222222222"
DOCUMENT = "33333333-3333-3333-3333-333333333333"


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = getattr(conn, "rowcount", 0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("fake database failure")

    def executemany(self, sql, rows):
        rows = list(rows)
        self.conn.executemany_calls.append((sql, rows))
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("fake database failure")

    def fetchone(self):
        return self.conn.fetchone_queue.pop(0) \
            if self.conn.fetchone_queue else None

    def fetchall(self):
        return list(self.conn.fetchall_rows)


class FakeConnection:
    def __init__(self):
        self.executed = []
        self.executemany_calls = []
        self.fetchone_queue = []
        self.fetchall_rows = []
        self.transactions = []  # ("enter", None) / ("exit", exc type)
        self.fail_on = None

    def cursor(self):
        return FakeCursor(self)

    @contextmanager
    def transaction(self):
        self.transactions.append(("enter", None))
        try:
            yield
        except BaseException as exc:
            self.transactions.append(("exit", type(exc).__name__))
            raise
        self.transactions.append(("exit", None))


class FakePool:
    """Stands in for psycopg_pool.ConnectionPool: every checkout
    yields the same recording fake connection."""

    def __init__(self):
        self.fake = FakeConnection()
        self.closed = False

    @contextmanager
    def connection(self):
        yield self.fake

    def close(self):
        self.closed = True


def make_repo():
    repo = PostgresRepository.__new__(PostgresRepository)
    repo._pool = FakePool()
    # Test convenience alias for the recording connection.
    repo._conn = repo._pool.fake
    return repo


def test_create_document_batched_parents_before_children_in_transaction():
    repo = make_repo()
    # Child deliberately first in the input: storage order must
    # still put parents before children (parent_id foreign key).
    chunks = [
        {"ref": "c1", "parent_ref": "p1", "page": 1, "index": 0,
         "text": "child text", "section": "Intro", "embedding": None},
        {"ref": "p1", "page": 1, "index": 0, "text": "parent text",
         "section": "Intro", "embedding": None},
        {"ref": "p2", "page": 2, "index": 1, "text": "second parent",
         "section": "", "embedding": [0.5] * 384},
    ]
    doc = repo.create_document(
        WORKSPACE, "notes.docx", 2, chunks, extractor="docx",
        status="processing", warning="heads up")

    conn = repo._conn
    assert conn.transactions == [("enter", None), ("exit", None)]
    # Document row first, then cache invalidation (same
    # transaction); chunks go in as one batched insert.
    assert len(conn.executed) == 2
    assert "delete from generated_items" in conn.executed[1][0]
    assert "document_id is null" in conn.executed[1][0]
    assert conn.executed[1][1] == (WORKSPACE,)
    doc_sql, doc_params = conn.executed[0]
    assert "insert into documents" in doc_sql
    assert doc_params[0] == doc["id"]
    assert doc_params[1:9] == (WORKSPACE, "notes.docx", 2, "docx", 0,
                               "processing", None, "heads up")
    assert "processing_started_at" in doc_sql
    # Processing documents stamp the attempt start (= created_at
    # here); the stale sweep keys off it, not created_at.
    assert doc_params[9] is not None
    assert doc_params[9] == doc_params[10]
    assert doc["processing_started_at"] == doc["created_at"]
    assert len(conn.executemany_calls) == 1
    chunk_sql, rows = conn.executemany_calls[0]
    assert "insert into chunks" in chunk_sql
    assert "%s::vector" in chunk_sql
    # Parents first (input order kept within each group), child last
    # and linked to the parent id minted in the same batch.
    assert [row[5] for row in rows] == [
        "parent text", "second parent", "child text"]
    parent_id = rows[0][0]
    assert rows[0][8] is None and rows[1][8] is None
    assert rows[2][8] == parent_id
    assert all(row[1] == doc["id"] and row[2] == WORKSPACE
               for row in rows)
    assert rows[0][7] is None  # unembedded stays NULL
    assert rows[1][7].startswith("[0.50000000,")
    assert doc["status"] == "processing"
    assert doc["chunk_count"] == 3


def test_create_document_chunk_failure_rolls_back_transaction():
    repo = make_repo()
    repo._conn.fail_on = "insert into chunks"
    with pytest.raises(RuntimeError):
        repo.create_document(
            WORKSPACE, "notes.txt", 1,
            [{"page": 1, "index": 0, "text": "hello",
              "embedding": None}])
    # The document insert ran inside the same transaction, so the
    # failure exits it with the exception — no orphan document.
    assert repo._conn.transactions == [
        ("enter", None), ("exit", "RuntimeError")]


def test_list_documents_stale_sweep_anonymous_matches_nothing():
    repo = make_repo()
    assert repo.list_documents(WORKSPACE, owner_id=None) == []
    stale_sql, stale_params = repo._conn.executed[0]
    select_sql, select_params = repo._conn.executed[1]
    # Anonymous predicate is `false`: the sweep can touch nothing.
    assert "update documents d set status = 'failed'" in stale_sql
    assert "and false and d.status = 'processing'" in stale_sql
    assert ("coalesce(d.processing_started_at, d.created_at) "
            "< now() - interval '20 minutes'") in stale_sql
    assert "and d.workspace_id = %s" in stale_sql
    assert stale_params == [STALE_PROCESSING_ERROR, WORKSPACE]
    assert "from documents d" in select_sql
    assert "where false" in select_sql
    assert select_params == [WORKSPACE]


def test_list_documents_stale_sweep_signed_in_scoped_to_owner():
    repo = make_repo()
    assert repo.list_documents(WORKSPACE, owner_id=OWNER) == []
    stale_sql, stale_params = repo._conn.executed[0]
    select_sql, select_params = repo._conn.executed[1]
    assert "and w.owner_id = %s and d.status = 'processing'" \
        in stale_sql
    assert stale_params == [STALE_PROCESSING_ERROR, OWNER, WORKSPACE]
    assert "where w.owner_id = %s" in select_sql
    assert select_params == [OWNER, WORKSPACE]

    # Unscoped listing: no workspace parameter anywhere.
    repo = make_repo()
    repo.list_documents(owner_id=OWNER)
    assert repo._conn.executed[0][1] == [STALE_PROCESSING_ERROR, OWNER]
    assert repo._conn.executed[1][1] == [OWNER]


def test_update_document_status_guarded_to_processing():
    repo = make_repo()
    created = datetime(2026, 12, 30, tzinfo=timezone.utc)
    repo._conn.fetchone_queue = [{
        "id": DOCUMENT, "workspace_id": WORKSPACE,
        "filename": "notes.docx", "pages": 1, "extractor": "docx",
        "pages_needing_ocr": 0, "status": "ready", "error": None,
        "warning": None, "processing_started_at": created,
        "created_at": created, "chunk_count": 7}]
    doc = repo.update_document_status(DOCUMENT, "ready")
    sql, params = repo._conn.executed[0]
    # The guard is what stops a late job resurrecting a document
    # the stale sweep already marked failed.
    assert "where id = %s and coalesce(status, 'ready') = %s" in sql
    # Entering processing restarts the stale-sweep clock.
    assert ("processing_started_at = case when %s = 'processing' "
            "then now() else processing_started_at end") in sql
    assert params == ("ready", None, None, "ready", DOCUMENT,
                      "processing")
    assert doc["processing_started_at"] == created.isoformat()
    assert doc["status"] == "ready"
    assert doc["chunk_count"] == 7
    assert doc["created_at"] == created.isoformat()

    # No row updated (already failed/ready/deleted) -> None.
    repo = make_repo()
    assert repo.update_document_status(
        DOCUMENT, "failed", error="x") is None


def test_set_chunk_embeddings_batched_in_transaction_and_clears():
    repo = make_repo()
    repo.set_chunk_embeddings([
        ("chunk-1", [0.25] * 384),
        ("chunk-2", None),  # partial-batch rollback clears to NULL
    ])
    conn = repo._conn
    assert conn.transactions == [("enter", None), ("exit", None)]
    assert len(conn.executemany_calls) == 1
    sql, rows = conn.executemany_calls[0]
    assert sql == "update chunks set embedding = %s::vector " \
                  "where id = %s"
    assert rows[0][0].startswith("[0.25000000,")
    assert rows[0][1] == "chunk-1"
    assert rows[1] == (None, "chunk-2")

    # Empty batch: no transaction, no statement.
    repo = make_repo()
    repo.set_chunk_embeddings([])
    assert repo._conn.transactions == []
    assert repo._conn.executemany_calls == []


def test_update_document_status_retry_restarts_stale_clock():
    # Retrying a stale-failed document: the claim transition into
    # "processing" must stamp processing_started_at=now(), or the
    # next listing's stale sweep (keyed off that column) would
    # instantly re-fail it for its ancient created_at.
    repo = make_repo()
    started = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    repo._conn.fetchone_queue = [{
        "id": DOCUMENT, "workspace_id": WORKSPACE,
        "filename": "notes.docx", "pages": 1, "extractor": "docx",
        "pages_needing_ocr": 0, "status": "processing",
        "error": None, "warning": None,
        "processing_started_at": started,
        "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
        "chunk_count": 7}]
    doc = repo.update_document_status(
        DOCUMENT, "processing", expected_status="failed")
    sql, params = repo._conn.executed[0]
    assert ("processing_started_at = case when %s = 'processing' "
            "then now() else processing_started_at end") in sql
    assert params == ("processing", None, None, "processing",
                      DOCUMENT, "failed")
    assert doc["processing_started_at"] == started.isoformat()
