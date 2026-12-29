"""The repository interface every backend implements.

Data shapes are plain dicts, matching the API responses:

- workspace: {"id", "name", "description",
              "owner_id" (Supabase user id | None — None marks the
              legacy/shared workspaces from before accounts; see the
              workspace methods below for the ownership rules),
              "exam_date" ("YYYY-MM-DD" | None — the optional exam
              date for the light planner, Batch 4 Runner-up 5)}
- document:  {"id", "workspace_id", "filename", "pages", "chunk_count",
              "extractor", "pages_needing_ocr"}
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

    def seed_if_empty(self) -> None: ...
    # Counts are scoped like every other read: owner_id=None counts
    # only unowned workspaces and their documents/chunks.
    def counts(self, owner_id: str | None = None) -> dict: ...

    # workspaces — ownership (Batch 4 Gap 5): every method takes an
    # optional owner_id, the *verified* caller's user id. None means
    # anonymous (no/invalid token, or accounts disabled) and exposes
    # ONLY legacy unowned workspaces (owner_id IS NULL) — it must
    # never disable ownership filtering. With an owner_id: create
    # stamps it, list returns the caller's own plus legacy unowned
    # workspaces, and get/update/delete treat another user's (or, for
    # anonymous, any owned) workspace as missing. The same rule
    # scopes every document/chunk/flashcard/generated read below:
    # rows are visible only through a workspace visible to owner_id.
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

    # documents and chunks
    def create_document(self, workspace_id: str, filename: str, pages: int,
                        chunks: list[dict], extractor: str = "pypdf",
                        pages_needing_ocr: int = 0) -> dict: ...
    def list_documents(self, workspace_id: str | None = None,
                       owner_id: str | None = None) -> list[dict]: ...
    # Deletes the document and everything generated from it (chunks,
    # document-scoped generated items and flashcards). Returns False
    # when it does not exist or its workspace is not visible to
    # owner_id.
    def delete_document(self, document_id: str,
                        owner_id: str | None = None) -> bool: ...
    def list_chunks(self, workspace_id: str | None = None,
                    owner_id: str | None = None) -> list[dict]: ...
    def get_chunk(self, chunk_id: str,
                  owner_id: str | None = None) -> dict | None: ...

    # vector search: returns chunk dicts nearest to the query embedding,
    # each with a "similarity" score
    def search_by_embedding(self, embedding: list[float],
                            workspace_id: str | None,
                            top_k: int = 4,
                            owner_id: str | None = None) -> list[dict]: ...

    # keyword search: returns chunk dicts ranked by keyword relevance,
    # each with a "keyword_score"
    def search_by_keyword(self, question: str,
                          workspace_id: str | None,
                          top_k: int = 20,
                          owner_id: str | None = None) -> list[dict]: ...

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
