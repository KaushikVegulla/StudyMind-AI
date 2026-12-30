"""The repository interface every backend implements.

Data shapes are plain dicts, matching the API responses:

- workspace: {"id", "name", "description",
              "owner_id" (Supabase user id | None — None marks rows
              from before accounts, which are visible to nobody;
              see the workspace methods below for the rules),
              "exam_date" ("YYYY-MM-DD" | None — the optional exam
              date for the light planner, Batch 4 Runner-up 5)}
- document:  {"id", "workspace_id", "filename", "pages", "chunk_count",
              "extractor", "pages_needing_ocr",
              "status" ("processing" | "ready" | "failed" — rows from
              before async ingestion are "ready"),
              "error" (readable failure message | None),
              "warning" (readable non-fatal warning | None),
              "searchable_chunks" / "embedded_chunks" (ints — how
              many searchable chunks exist / carry an embedding, so
              status+warning can be checked against reality),
              "created_at" (ISO timestamp | None)}
- chunk:     {"id", "document_id", "workspace_id", "filename",
              "page", "index", "text", "section",
              "embedding" (list[float] | None),
              "parent_id" (chunk id | None — set on child chunks used
              for parent-child retrieval)}
- flashcard: {"id", "workspace_id", "document_id", "front", "back",
              "ease_factor", "interval_days", "repetitions", "due_at",
              "fsrs_stability", "fsrs_difficulty", "last_review_at"}
              (the scheduling engine — services/scheduling.py — fills
              the fields of the active engine; the rest stay at their
              defaults)
- generated: cached summary/flashcards/quiz payloads, keyed by
  workspace + document + kind + count (see the generation cache
  methods below)
"""
from __future__ import annotations

from typing import Protocol


class Repository(Protocol):
    name: str

    # Release backend resources (Postgres connection pool) on
    # shutdown/reset; the in-memory backend is a no-op.
    def close(self) -> None: ...

    # No seeding method: startup never creates workspaces.
    # Counts are scoped like every other read: owner_id=None
    # counts nothing; a signed-in caller counts only their own.
    def counts(self, owner_id: str | None = None) -> dict: ...

    # workspaces — ownership: every method takes an optional
    # owner_id, the *verified* caller's user id. None means
    # anonymous (no/invalid token, or accounts disabled) and
    # exposes NOTHING — it must never disable ownership
    # filtering, and unowned rows (owner_id IS NULL) are visible
    # to nobody. With an owner_id: create stamps it, list returns
    # only the caller's own workspaces, and get/update/delete
    # treat any other workspace as missing. The same rule scopes
    # every document/chunk/flashcard/generated read below: rows
    # are visible only through a workspace visible to owner_id.
    def list_workspaces(self, owner_id: str | None = None) -> list[dict]: ...
    def create_workspace(self, name: str, description: str,
                         owner_id: str | None = None,
                         exam_date: str | None = None) -> dict: ...
    def get_workspace(self, workspace_id: str,
                      owner_id: str | None = None) -> dict | None: ...
    # Partial update: ``fields`` carries only the keys the caller
    # wants changed (name / description / exam_date); an exam_date of
    # None in fields clears the date. Returns the updated workspace,
    # or None when it does not exist (or is not visible to owner_id).
    def update_workspace(self, workspace_id: str, fields: dict,
                         owner_id: str | None = None) -> dict | None: ...
    def delete_workspace(self, workspace_id: str,
                         owner_id: str | None = None) -> bool: ...

    # documents and chunks. Async ingestion: a large document is
    # created with status="processing" and its chunks stored
    # unembedded; a background job embeds them and flips the status
    # to "ready" (or "failed" with a readable error). Pending/failed
    # chunks are invisible to list_chunks and both searches, and
    # counts() counts ready documents/chunks only — but
    # list_documents includes every status so the owner can see a
    # document that is still processing or that failed. A document
    # still "processing" more than 20 minutes after
    # processing_started_at (falling back to created_at for rows
    # predating that column) is marked "failed" (interrupted)
    # when listed: the background job
    # lives in this process, so a restart mid-ingest leaves exactly
    # that stale row behind, and listing is where it is healed.
    def create_document(self, workspace_id: str, filename: str, pages: int,
                        chunks: list[dict], extractor: str = "pypdf",
                        pages_needing_ocr: int = 0,
                        status: str = "ready",
                        error: str | None = None,
                        warning: str | None = None) -> dict: ...
    # Flip a document's status, replacing error/warning, guarded
    # to documents still in expected_status ("processing" for the
    # background ingest job — a late job must never resurrect a
    # stale-swept "failed" document; the retry-embeddings claim
    # passes the status it observed). Returns the updated
    # document, or None when missing or no longer in that status.
    def update_document_status(self, document_id: str, status: str,
                               error: str | None = None,
                               warning: str | None = None,
                               expected_status: str = "processing"
                               ) -> dict | None: ...
    # One document by id, owner-scoped like list_documents (every
    # status); None when missing or not visible to owner_id.
    def get_document(self, document_id: str,
                     owner_id: str | None = None) -> dict | None: ...
    # Internal (background ingest job): every chunk of one document
    # regardless of status/owner — never exposed through the API,
    # which is why it takes no owner_id.
    def get_document_chunks(self, document_id: str) -> list[dict]: ...
    # Internal (background ingest job): store embeddings for
    # (chunk_id, vector) pairs, one batch at a time. A None vector
    # clears a chunk's embedding (partial-batch rollback).
    def set_chunk_embeddings(self, pairs: list[tuple]) -> None: ...
    def list_documents(self, workspace_id: str | None = None,
                       owner_id: str | None = None) -> list[dict]: ...
    # Deletes the document and everything generated from it (chunks,
    # document-scoped generated items and flashcards). Returns False
    # when it does not exist or its workspace is not visible to
    # owner_id.
    def delete_document(self, document_id: str,
                        owner_id: str | None = None) -> bool: ...
    # searchable_only drops parent chunks that have children in
    # the backend query itself (SQL NOT EXISTS on Postgres), so
    # callers never load every chunk to filter parents out.
    # include_embeddings=False avoids transferring vectors to
    # callers that only read text (generation).
    def list_chunks(self, workspace_id: str | None = None,
                    owner_id: str | None = None,
                    searchable_only: bool = False,
                    include_embeddings: bool = True,
                    document_id: str | None = None) -> list[dict]: ...
    def count_ready_chunks(self, workspace_id: str | None = None,
                           owner_id: str | None = None) -> int: ...
    def get_chunk(self, chunk_id: str,
                  owner_id: str | None = None) -> dict | None: ...
    # Batch parent-context fetch: one query, no embeddings.
    def get_chunks_by_ids(self, chunk_ids: list[str],
                          owner_id: str | None = None) -> list[dict]: ...

    # vector search: returns chunk dicts nearest to the query embedding,
    # each with a "similarity" score
    def search_by_embedding(self, embedding: list[float],
                            workspace_id: str | None,
                            top_k: int = 4,
                            owner_id: str | None = None,
                            searchable_only: bool = False) -> list[dict]: ...

    # keyword search: returns chunk dicts ranked by keyword relevance,
    # each with a "keyword_score"
    def search_by_keyword(self, question: str,
                          workspace_id: str | None,
                          top_k: int = 20,
                          owner_id: str | None = None,
                          searchable_only: bool = False) -> list[dict]: ...

    # flashcards with scheduling state (services/scheduling.py picks
    # the engine: FSRS by default, SM-2 when SRS_ENGINE=sm2)
    def save_flashcards(self, workspace_id: str,
                        document_id: str | None,
                        cards: list[dict]) -> list[dict]: ...
    def list_due_flashcards(self, workspace_id: str | None = None,
                            document_id: str | None = None,
                            now: str | None = None,
                            owner_id: str | None = None) -> list[dict]: ...
    def get_flashcard(self, flashcard_id: str,
                      owner_id: str | None = None) -> dict | None: ...
    # Removes one flashcard. Returns False when it does not exist or
    # its workspace is not visible to owner_id.
    def delete_flashcard(self, flashcard_id: str,
                         owner_id: str | None = None) -> bool: ...
    def update_flashcard_review(self, flashcard_id: str,
                                state: dict,
                                owner_id: str | None = None) -> dict | None: ...
    # every flashcard (any state), optionally scoped to one workspace —
    # feeds the analytics overview (services/analytics.py)
    def list_flashcards(self, workspace_id: str | None = None,
                        owner_id: str | None = None) -> list[dict]: ...

    # generation cache: one stored payload per
    # (workspace, document, kind, count); None document = whole workspace
    def get_generated(self, workspace_id: str, document_id: str | None,
                      kind: str, count: int,
                      owner_id: str | None = None) -> dict | None: ...
    def save_generated(self, workspace_id: str, document_id: str | None,
                       kind: str, count: int, payload: dict,
                       owner_id: str | None = None) -> None: ...
    # the most recently stored payload of one kind for a workspace,
    # whatever document/count it was generated with — feeds the
    # study-pack export (routers/export.py), which cannot know the
    # count a past generation used
    def latest_generated(self, workspace_id: str,
                         kind: str,
                         owner_id: str | None = None) -> dict | None: ...
    # Drop workspace-scoped cache (+ one document's when given).
    # Material create/delete/ready-flip invalidate inside the
    # repository already; this is the explicit entry point.
    def invalidate_generated(self, workspace_id: str,
                             document_id: str | None = None,
                             owner_id: str | None = None) -> int: ...
