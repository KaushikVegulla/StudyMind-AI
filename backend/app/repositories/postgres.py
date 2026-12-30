"""Postgres + pgvector repository (Supabase).

Activated by setting DATABASE_URL to the Supabase Postgres connection
string. The schema is the one in supabase/schema.sql; ``ensure_schema``
applies it idempotently on first use so a fresh project needs no manual
step beyond creating the project.

Embeddings are stored as pgvector ``vector(384)`` and searched with the
cosine-distance operator ``<=>`` — the same ranking the in-memory backend
approximates, so behaviour matches between local and deployed runs.
"""
from __future__ import annotations

import functools
import json
import pathlib
import threading
import uuid
from datetime import datetime, timezone

# A document still "processing" this long after creation is treated
# as interrupted (the background ingest job died with a process
# restart) and marked "failed" when listed. Keep in step with the
# in-memory repository.
STALE_PROCESSING_ERROR = (
    "Processing was interrupted before this document finished "
    "indexing. Please delete it and upload it again.")


def _locked(fn):
    """Serialise repository calls around the single shared psycopg
    connection, which is not safe for concurrent use: request
    threads (threadpool) and the background ingest thread would
    otherwise interleave statements on one connection. RLock
    because some methods call sibling methods (save_generated ->
    get_workspace). Embedding itself happens outside the repository,
    so the lock is only ever held for database work."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


SCHEMA_PATH = pathlib.Path(__file__).resolve().parents[3] / "supabase" / "schema.sql"


def _vector_literal(embedding: list[float] | None) -> str | None:
    if embedding is None:
        return None
    return "[" + ",".join(f"{float(x):.8f}" for x in embedding) + "]"


class PostgresRepository:
    name = "postgres"

    def __init__(self, database_url: str) -> None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "psycopg is not installed - see backend/requirements.txt"
            ) from exc
        # prepare_threshold=None disables psycopg prepared statements.
        # Through Supabase's transaction pooler (port 6543) the server
        # connection behind ours is recycled between transactions, so
        # a prepared statement name can already exist on the "new"
        # connection: the first /health after a deploy failed with
        # psycopg.errors.DuplicatePreparedStatement in counts().
        # Prepared statements buy nothing at this app's query rate.
        self._lock = threading.RLock()
        self._conn = psycopg.connect(database_url, row_factory=dict_row,
                                     autocommit=True,
                                     prepare_threshold=None)
        self.ensure_schema()

    # -- schema --------------------------------------------------------------
    @_locked
    def ensure_schema(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        with self._conn.cursor() as cur:
            cur.execute(sql)

    # No seeding: subjects are created by signed-in users only.
    # Startup never creates workspaces; existing rows are untouched.

    @_locked
    def counts(self, owner_id: str | None = None) -> dict:
        # Scoped to workspaces visible to the caller, like every
        # other read — global totals would leak other tenants'
        # activity through analytics/health.
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "select (select count(*) from workspaces w "
                f"where {predicate}) as workspaces, "
                # Ready-only: processing/failed documents are not
                # study material yet (or ever).
                "(select count(*) from documents d "
                "join workspaces w on w.id = d.workspace_id "
                f"where {predicate} "
                "and coalesce(d.status, 'ready') = 'ready') as documents, "
                "(select count(*) from chunks c "
                "join documents d on d.id = c.document_id "
                "join workspaces w on w.id = c.workspace_id "
                f"where {predicate} "
                "and coalesce(d.status, 'ready') = 'ready') as chunks",
                params * 3,
            )
            return dict(cur.fetchone())

    # -- workspaces ------------------------------------------------------------
    # Ownership: _owner_predicate is applied on EVERY
    # workspace-scoped query. A verified caller sees only their
    # own rows; anonymous (owner_id None: no/invalid token, or
    # accounts disabled) sees nothing, and unowned rows are
    # visible to nobody. There is no code path where omitting
    # the token drops the predicate.
    # exam_date is cast to text so it round-trips as the plain
    # "YYYY-MM-DD" string the API uses everywhere; read raw, psycopg
    # would hand back a datetime.date and the JSON shape would differ
    # from the in-memory backend.
    _WORKSPACE_COLUMNS = ("id::text, name, description, owner_id::text, "
                          "exam_date::text")

    @staticmethod
    def _owner_predicate(owner_id: str | None,
                         alias: str = "") -> tuple[str, tuple]:
        """SQL fragment + params restricting workspaces to those
        visible to ``owner_id``. Anonymous (None) matches nothing
        (``false``); a signed-in caller matches only their own
        rows. ``alias`` qualifies the column for joins."""
        column = f"{alias}.owner_id" if alias else "owner_id"
        if owner_id is None:
            return "false", ()
        return f"{column} = %s", (owner_id,)

    @_locked
    def list_workspaces(self, owner_id: str | None = None) -> list[dict]:
        predicate, params = self._owner_predicate(owner_id)
        sql = (f"select {self._WORKSPACE_COLUMNS} from workspaces "
               f"where {predicate} order by created_at")
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    @_locked
    def create_workspace(self, name: str, description: str,
                         owner_id: str | None = None,
                         exam_date: str | None = None) -> dict:
        with self._conn.cursor() as cur:
            cur.execute(
                "insert into workspaces (name, description, owner_id, "
                "exam_date) values (%s, %s, %s, %s) "
                f"returning {self._WORKSPACE_COLUMNS}",
                (name, description, owner_id, exam_date),
            )
            return dict(cur.fetchone())

    @_locked
    def update_workspace(self, workspace_id: str, fields: dict,
                         owner_id: str | None = None) -> dict | None:
        # Column names come only from this fixed whitelist — never
        # from the request — and every value stays a parameter.
        updates = {k: fields[k] for k in
                   ("name", "description", "exam_date") if k in fields}
        if not updates:
            return self.get_workspace(workspace_id, owner_id)
        assignments = ", ".join(f"{key} = %s" for key in updates)
        predicate, predicate_params = self._owner_predicate(owner_id)
        sql = (f"update workspaces set {assignments} "
               f"where id = %s and {predicate} "
               f"returning {self._WORKSPACE_COLUMNS}")
        params: tuple = (*updates.values(), workspace_id,
                         *predicate_params)
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    @_locked
    def get_workspace(self, workspace_id: str,
                      owner_id: str | None = None) -> dict | None:
        predicate, predicate_params = self._owner_predicate(owner_id)
        sql = (f"select {self._WORKSPACE_COLUMNS} from workspaces "
               f"where id = %s and {predicate}")
        params: tuple = (workspace_id, *predicate_params)
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    @_locked
    def delete_workspace(self, workspace_id: str,
                         owner_id: str | None = None) -> bool:
        predicate, predicate_params = self._owner_predicate(owner_id)
        sql = f"delete from workspaces where id = %s and {predicate}"
        params: tuple = (workspace_id, *predicate_params)
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.rowcount > 0

    # -- documents and chunks ----------------------------------------------------
    @_locked
    def create_document(self, workspace_id: str, filename: str, pages: int,
                        chunks: list[dict], extractor: str = "pypdf",
                        pages_needing_ocr: int = 0,
                        status: str = "ready",
                        error: str | None = None,
                        warning: str | None = None) -> dict:
        # Client-generated ids let every chunk go in as one batched
        # executemany (parents first, then children linked to the
        # parent ids minted here) instead of one round trip per
        # chunk — a large document was 165 sequential inserts.
        doc_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc)
        ref_to_id: dict[str, str] = {}
        ordered = sorted(chunks, key=lambda c: bool(c.get("parent_ref")))
        rows = []
        for chunk in ordered:
            chunk_id = str(uuid.uuid4())
            if chunk.get("ref"):
                ref_to_id[chunk["ref"]] = chunk_id
            parent_id = None
            if chunk.get("parent_ref"):
                parent_id = ref_to_id.get(chunk["parent_ref"])
            rows.append((chunk_id, doc_id, workspace_id, chunk["page"],
                         chunk["index"], chunk["text"],
                         chunk.get("section", ""),
                         _vector_literal(chunk.get("embedding")),
                         parent_id))
        # One transaction: a failed chunk insert must not leave an
        # orphan document behind (the connection is autocommit).
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute(
                "insert into documents (id, workspace_id, filename, "
                "pages, extractor, pages_needing_ocr, status, error, "
                "warning, processing_started_at, created_at) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (doc_id, workspace_id, filename, pages, extractor,
                 pages_needing_ocr, status, error, warning,
                 created_at if status == "processing" else None,
                 created_at),
            )
            if rows:
                cur.executemany(
                    "insert into chunks (id, document_id, workspace_id, "
                    "page, chunk_index, text, section, embedding, "
                    "parent_id) values (%s, %s, %s, %s, %s, %s, %s, "
                    "%s::vector, %s)",
                    rows,
                )
        parents = {c.get("parent_ref") for c in chunks
                   if c.get("parent_ref")}
        searchable = [c for c in chunks
                      if c.get("ref") not in parents]
        return {"id": doc_id, "workspace_id": workspace_id,
                "filename": filename, "pages": pages,
                "chunk_count": len(chunks),
                "searchable_chunks": len(searchable),
                "embedded_chunks": sum(
                    1 for c in searchable if c.get("embedding")),
                "extractor": extractor,
                "pages_needing_ocr": pages_needing_ocr,
                "status": status, "error": error, "warning": warning,
                "processing_started_at": (
                    created_at.isoformat()
                    if status == "processing" else None),
                "created_at": created_at.isoformat()}

    @_locked
    def update_document_status(self, document_id: str, status: str,
                               error: str | None = None,
                               warning: str | None = None,
                               expected_status: str = "processing"
                               ) -> dict | None:
        with self._conn.cursor() as cur:
            cur.execute(
                # Entering "processing" (upload claim / retry)
                # restarts the stale-sweep clock; other transitions
                # keep the attempt's start for the record.
                "update documents set status = %s, error = %s, "
                "warning = %s, processing_started_at = "
                "case when %s = 'processing' then now() "
                "else processing_started_at end "
                "where id = %s "
                "and coalesce(status, 'ready') = %s returning id::text, "
                "workspace_id::text, filename, pages, "
                "coalesce(extractor, 'pypdf') as extractor, "
                "coalesce(pages_needing_ocr, 0) as pages_needing_ocr, "
                "status, error, warning, processing_started_at, "
                "created_at, "
                "(select count(*) from chunks c "
                "where c.document_id = documents.id) as chunk_count, "
                + self._EMBEDDING_COUNTS_SQL.format(doc="documents.id"),
                (status, error, warning, status, document_id,
                 expected_status),
            )
            row = cur.fetchone()
            return self._document_row(row) if row else None

    @_locked
    def get_document_chunks(self, document_id: str) -> list[dict]:
        # Internal: the background ingest job reads a processing
        # document's chunks before they become visible to anyone.
        with self._conn.cursor() as cur:
            cur.execute(
                f"select {self._CHUNK_COLUMNS}, "
                "c.embedding::text as embedding "
                "from chunks c join documents d on d.id = c.document_id "
                "where c.document_id = %s "
                "order by c.page, c.chunk_index, "
                "(c.parent_id is not null)",
                (document_id,))
            return [self._chunk_row(r) for r in cur.fetchall()]

    @_locked
    def set_chunk_embeddings(self, pairs: list[tuple]) -> None:
        if not pairs:
            return
        # One transaction: a batch is stored whole or not at all,
        # never half-written by a mid-executemany failure.
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.executemany(
                "update chunks set embedding = %s::vector where id = %s",
                [(_vector_literal(vector), chunk_id)
                 for chunk_id, vector in pairs],
            )

    # Searchable = child chunks, plus parents with no children
    # (the same definition ingestion embeds).
    _EMBEDDING_COUNTS_SQL = (
        "(select count(*) from chunks c where c.document_id = {doc} "
        "and (c.parent_id is not null or not exists "
        "(select 1 from chunks ch where ch.parent_id = c.id))) "
        "as searchable_chunks, "
        "(select count(*) from chunks c where c.document_id = {doc} "
        "and c.embedding is not null "
        "and (c.parent_id is not null or not exists "
        "(select 1 from chunks ch where ch.parent_id = c.id))) "
        "as embedded_chunks")

    @staticmethod
    def _document_row(row: dict) -> dict:
        doc = dict(row)
        doc.setdefault("status", "ready")
        if doc.get("status") is None:
            doc["status"] = "ready"
        doc.setdefault("error", None)
        doc.setdefault("warning", None)
        doc.setdefault("processing_started_at", None)
        doc.setdefault("searchable_chunks", 0)
        doc.setdefault("embedded_chunks", 0)
        for key in ("created_at", "processing_started_at"):
            value = doc.get(key)
            if value is not None and not isinstance(value, str):
                doc[key] = value.isoformat()
        return doc

    @_locked
    def list_documents(self, workspace_id: str | None = None,
                       owner_id: str | None = None) -> list[dict]:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        # Heal interrupted ingests first: a document still
        # "processing" 20+ minutes after its current attempt
        # started (created_at for pre-column rows) lost its
        # background job to a process restart. Scoped to the
        # caller's visible documents, like the listing itself.
        stale_sql = (
            "update documents d set status = 'failed', error = %s "
            "from workspaces w where w.id = d.workspace_id "
            f"and {predicate} and d.status = 'processing' "
            "and coalesce(d.processing_started_at, d.created_at) "
            "< now() - interval '20 minutes'")
        stale_params = [STALE_PROCESSING_ERROR, *params]
        if workspace_id:
            stale_sql += " and d.workspace_id = %s"
            stale_params.append(workspace_id)
        # Every status is listed (owner-scoped as always) so the
        # owner sees processing/failed documents; only their chunks
        # are hidden until ready.
        sql = ("select d.id::text, d.workspace_id::text, d.filename, "
               "d.pages, coalesce(d.extractor, 'pypdf') as extractor, "
               "coalesce(d.pages_needing_ocr, 0) as "
               "pages_needing_ocr, coalesce(d.status, 'ready') as "
               "status, d.error, d.warning, "
               "d.processing_started_at, d.created_at, "
               "(select count(*) from chunks c "
               "where c.document_id = d.id) as chunk_count, "
               + self._EMBEDDING_COUNTS_SQL.format(doc="d.id") + " "
               "from documents d "
               "join workspaces w on w.id = d.workspace_id "
               f"where {predicate}")
        params = list(params)
        if workspace_id:
            sql += " and d.workspace_id = %s"
            params.append(workspace_id)
        sql += " order by d.created_at"
        with self._conn.cursor() as cur:
            cur.execute(stale_sql, stale_params)
            cur.execute(sql, params)
            return [self._document_row(r) for r in cur.fetchall()]

    @_locked
    def get_document(self, document_id: str,
                     owner_id: str | None = None) -> dict | None:
        # Owner-scoped single-document read (every status), via
        # the same listing path so the stale-processing sweep and
        # row shape stay identical.
        for doc in self.list_documents(owner_id=owner_id):
            if doc["id"] == document_id:
                return doc
        return None

    @_locked
    def delete_document(self, document_id: str,
                        owner_id: str | None = None) -> bool:
        # Chunks, generated items and flashcards reference the
        # document with ON DELETE CASCADE, so one delete clears all
        # of them. The ownership check runs for anonymous callers
        # too (anonymous matches nothing) — never skipped.
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "select d.id from documents d join workspaces w "
                "on w.id = d.workspace_id where d.id = %s and "
                f"{predicate}",
                (document_id, *params))
            if cur.fetchone() is None:
                return False
            cur.execute("delete from documents where id = %s",
                        (document_id,))
            return cur.rowcount > 0

    _CHUNK_COLUMNS = ("c.id::text, c.document_id::text, "
                      "c.workspace_id::text, d.filename, c.page, "
                      "c.chunk_index as index, c.text, "
                      "coalesce(c.section, '') as section, "
                      "c.parent_id::text as parent_id")

    @staticmethod
    def _chunk_row(row: dict) -> dict:
        row = dict(row)
        emb = row.get("embedding")
        if isinstance(emb, str):
            row["embedding"] = json.loads(emb)
        return row

    @_locked
    def list_chunks(self, workspace_id: str | None = None,
                    owner_id: str | None = None) -> list[dict]:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        sql = (f"select {self._CHUNK_COLUMNS}, "
               "c.embedding::text as embedding "
               "from chunks c join documents d on d.id = c.document_id "
               "join workspaces w on w.id = c.workspace_id "
               # Ready documents only: processing/failed chunks are
               # invisible to chat, generation and every reader.
               f"where {predicate} "
               "and coalesce(d.status, 'ready') = 'ready'")
        params = list(params)
        if workspace_id:
            sql += " and c.workspace_id = %s"
            params.append(workspace_id)
        sql += " order by c.page, c.chunk_index"
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return [self._chunk_row(r) for r in cur.fetchall()]

    @_locked
    def get_chunk(self, chunk_id: str,
                  owner_id: str | None = None) -> dict | None:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                f"select {self._CHUNK_COLUMNS}, "
                "c.embedding::text as embedding "
                "from chunks c join documents d on d.id = c.document_id "
                "join workspaces w on w.id = c.workspace_id "
                f"where c.id = %s and {predicate} "
                "and coalesce(d.status, 'ready') = 'ready'",
                (chunk_id, *params))
            row = cur.fetchone()
            return self._chunk_row(row) if row else None

    # -- vector search -------------------------------------------------------------
    @_locked
    def search_by_embedding(self, embedding: list[float],
                            workspace_id: str | None,
                            top_k: int = 4,
                            owner_id: str | None = None) -> list[dict]:
        literal = _vector_literal(embedding)
        predicate, predicate_params = self._owner_predicate(
            owner_id, alias="w")
        sql = ("select c.id::text, c.document_id::text, "
               "c.workspace_id::text, d.filename, c.page, "
               "c.chunk_index as index, c.text, "
               "coalesce(c.section, '') as section, "
               "c.parent_id::text as parent_id, "
               "1 - (c.embedding <=> %s::vector) as similarity "
               "from chunks c join documents d on d.id = c.document_id "
               "join workspaces w on w.id = c.workspace_id "
               f"where {predicate} and c.embedding is not null "
               "and coalesce(d.status, 'ready') = 'ready'")
        params: list = [literal, *predicate_params]
        if workspace_id:
            sql += " and c.workspace_id = %s"
            params.append(workspace_id)
        sql += " order by c.embedding <=> %s::vector limit %s"
        params += [literal, top_k]
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    # -- keyword search ----------------------------------------------------
    @_locked
    def search_by_keyword(self, question: str,
                          workspace_id: str | None,
                          top_k: int = 20,
                          owner_id: str | None = None) -> list[dict]:
        """Full-text ranking with tsvector and ts_rank. The GIN index in
        supabase/schema.sql makes this fast. Used as the keyword pool
        for hybrid RRF fusion in services/rag.py."""
        predicate, predicate_params = self._owner_predicate(
            owner_id, alias="w")
        sql = ("select c.id::text, c.document_id::text, "
               "c.workspace_id::text, d.filename, c.page, "
               "c.chunk_index as index, c.text, "
               "coalesce(c.section, '') as section, "
               "c.parent_id::text as parent_id, "
               "ts_rank(to_tsvector('english', c.text), "
               "plainto_tsquery('english', %s)) as keyword_score "
               "from chunks c join documents d on d.id = c.document_id "
               "join workspaces w on w.id = c.workspace_id "
               f"where {predicate} "
               "and coalesce(d.status, 'ready') = 'ready' and "
               "to_tsvector('english', c.text) @@ "
               "plainto_tsquery('english', %s)")
        params: list = [question, *predicate_params, question]
        if workspace_id:
            sql += " and c.workspace_id = %s"
            params.append(workspace_id)
        sql += " order by keyword_score desc limit %s"
        params.append(top_k)
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            rows = []
            for r in cur.fetchall():
                row = dict(r)
                row["keyword_score"] = float(row.get("keyword_score") or 0.0)
                rows.append(row)
            return rows

    # -- flashcards ------------------------------------------------------
    _FLASHCARD_COLUMNS = (
        "id::text, workspace_id::text, document_id::text, front, back, "
        "ease_factor, interval_days, repetitions, due_at, "
        "fsrs_stability, fsrs_difficulty, last_review_at")

    @staticmethod
    def _flashcard_columns(alias: str = "") -> str:
        """_FLASHCARD_COLUMNS qualified with a table alias, for joins
        against workspaces (where bare ``id`` would be ambiguous)."""
        prefix = f"{alias}." if alias else ""
        return ", ".join(
            f"{prefix}{column.strip()}"
            for column in PostgresRepository._FLASHCARD_COLUMNS.split(","))

    @staticmethod
    def _flashcard_row(row: dict) -> dict:
        card = dict(row)
        for field in ("due_at", "last_review_at"):
            value = card.get(field)
            if value is not None and not isinstance(value, str):
                card[field] = value.isoformat()
        card["ease_factor"] = float(card["ease_factor"])
        for field in ("fsrs_stability", "fsrs_difficulty"):
            if card.get(field) is not None:
                card[field] = float(card[field])
        return card

    @_locked
    def save_flashcards(self, workspace_id: str,
                        document_id: str | None,
                        cards: list[dict]) -> list[dict]:
        from ..services.scheduling import new_card_state

        saved = []
        with self._conn.cursor() as cur:
            for card in cards:
                state = new_card_state()
                cur.execute(
                    "insert into flashcards (workspace_id, document_id, "
                    "front, back, ease_factor, interval_days, repetitions, "
                    "due_at) values (%s, %s, %s, %s, %s, %s, %s, %s) "
                    f"returning {self._FLASHCARD_COLUMNS}",
                    (workspace_id, document_id, card["front"], card["back"],
                     state["ease_factor"], state["interval_days"],
                     state["repetitions"], state["due_at"]),
                )
                saved.append(self._flashcard_row(cur.fetchone()))
        return saved

    @_locked
    def list_due_flashcards(self, workspace_id: str | None = None,
                            document_id: str | None = None,
                            now: str | None = None,
                            owner_id: str | None = None) -> list[dict]:
        from ..services.srs import now_utc

        cutoff = now or now_utc().isoformat()
        predicate, predicate_params = self._owner_predicate(
            owner_id, alias="w")
        sql = (f"select {self._flashcard_columns('f')} "
               "from flashcards f "
               "join workspaces w on w.id = f.workspace_id "
               f"where {predicate} and f.due_at <= %s")
        params: list = [*predicate_params, cutoff]
        if workspace_id:
            sql += " and f.workspace_id = %s"
            params.append(workspace_id)
        if document_id:
            sql += " and f.document_id = %s"
            params.append(document_id)
        sql += " order by f.due_at"
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return [self._flashcard_row(r) for r in cur.fetchall()]

    @_locked
    def get_flashcard(self, flashcard_id: str,
                      owner_id: str | None = None) -> dict | None:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                f"select {self._flashcard_columns('f')} "
                "from flashcards f "
                "join workspaces w on w.id = f.workspace_id "
                f"where f.id = %s and {predicate}",
                (flashcard_id, *params))
            row = cur.fetchone()
            return self._flashcard_row(row) if row else None

    @_locked
    def delete_flashcard(self, flashcard_id: str,
                         owner_id: str | None = None) -> bool:
        # Ownership check runs for anonymous callers too (matches nothing;
        # workspaces only) — never skipped.
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "select f.id from flashcards f join workspaces w "
                "on w.id = f.workspace_id where f.id = %s and "
                f"{predicate}",
                (flashcard_id, *params))
            if cur.fetchone() is None:
                return False
            cur.execute("delete from flashcards where id = %s",
                        (flashcard_id,))
            return cur.rowcount > 0

    @_locked
    def list_flashcards(self, workspace_id: str | None = None,
                        owner_id: str | None = None) -> list[dict]:
        predicate, predicate_params = self._owner_predicate(
            owner_id, alias="w")
        sql = (f"select {self._flashcard_columns('f')} "
               "from flashcards f "
               "join workspaces w on w.id = f.workspace_id "
               f"where {predicate}")
        params: list = list(predicate_params)
        if workspace_id:
            sql += " and f.workspace_id = %s"
            params.append(workspace_id)
        sql += " order by f.due_at"
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return [self._flashcard_row(r) for r in cur.fetchall()]

    @_locked
    def update_flashcard_review(self, flashcard_id: str,
                                state: dict,
                                owner_id: str | None = None) -> dict | None:
        predicate, predicate_params = self._owner_predicate(
            owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "update flashcards as f set ease_factor = %s, "
                "interval_days = %s, repetitions = %s, due_at = %s, "
                "fsrs_stability = %s, fsrs_difficulty = %s, "
                "last_review_at = %s "
                "from workspaces w "
                "where f.id = %s and w.id = f.workspace_id "
                f"and {predicate} "
                f"returning {self._flashcard_columns('f')}",
                (state["ease_factor"], state["interval_days"],
                 state["repetitions"], state["due_at"],
                 state.get("fsrs_stability"), state.get("fsrs_difficulty"),
                 state.get("last_review_at"), flashcard_id,
                 *predicate_params),
            )
            row = cur.fetchone()
            return self._flashcard_row(row) if row else None

    # -- generation cache --------------------------------------------------
    @_locked
    def get_generated(self, workspace_id: str, document_id: str | None,
                      kind: str, count: int,
                      owner_id: str | None = None) -> dict | None:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "select g.content from generated_items g "
                "join workspaces w on w.id = g.workspace_id "
                f"where {predicate} and g.workspace_id = %s "
                "and g.document_id is not distinct from %s "
                "and g.kind = %s and g.item_count = %s",
                (*params, workspace_id, document_id, kind, count),
            )
            row = cur.fetchone()
            return dict(row["content"]) if row else None

    @_locked
    def latest_generated(self, workspace_id: str,
                         kind: str,
                         owner_id: str | None = None) -> dict | None:
        predicate, params = self._owner_predicate(owner_id, alias="w")
        with self._conn.cursor() as cur:
            cur.execute(
                "select g.content from generated_items g "
                "join workspaces w on w.id = g.workspace_id "
                f"where {predicate} and g.workspace_id = %s "
                "and g.kind = %s "
                "order by g.created_at desc limit 1",
                (*params, workspace_id, kind),
            )
            row = cur.fetchone()
            return dict(row["content"]) if row else None

    @_locked
    def save_generated(self, workspace_id: str, document_id: str | None,
                       kind: str, count: int, payload: dict,
                       owner_id: str | None = None) -> None:
        # Refuse to write into a workspace the caller cannot see
        # (routers gate this too; defence in depth).
        if self.get_workspace(workspace_id, owner_id=owner_id) is None:
            return
        with self._conn.cursor() as cur:
            cur.execute(
                "delete from generated_items where workspace_id = %s and "
                "document_id is not distinct from %s and kind = %s and "
                "item_count = %s",
                (workspace_id, document_id, kind, count),
            )
            cur.execute(
                "insert into generated_items (workspace_id, document_id, "
                "kind, item_count, content) values (%s, %s, %s, %s, %s)",
                (workspace_id, document_id, kind, count,
                 json.dumps(payload)),
            )
