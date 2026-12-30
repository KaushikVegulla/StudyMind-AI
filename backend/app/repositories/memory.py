"""In-memory repository: zero-setup backend for local runs and tests."""
from __future__ import annotations

import functools
import itertools
import math
import threading
from datetime import datetime, timedelta, timezone

# A document still "processing" this long after its current
# processing attempt started is treated
# as interrupted (the background ingest job died with a process
# restart) and marked "failed" when listed. Keep in step with the
# Postgres repository.
STALE_PROCESSING_AFTER = timedelta(minutes=20)
STALE_PROCESSING_ERROR = (
    "Processing was interrupted before this document finished "
    "indexing. Please delete it and upload it again.")


def _locked(fn):
    """Serialise repository calls: request threads and the
    background ingest thread share these dicts, and a status flip
    or chunk insert must never interleave with a read halfway
    through. RLock because some methods call sibling methods."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class MemoryRepository:
    name = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.workspaces: dict[str, dict] = {}
        self.documents: dict[str, dict] = {}
        self.chunks: dict[str, dict] = {}
        self.flashcards: dict[str, dict] = {}
        self.generated: dict[tuple, dict] = {}

    def _next_id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids)}"

    def close(self) -> None:
        """No-op: nothing to release (Postgres closes its pool)."""

    def _invalidate_workspace_cache(self, workspace_id: str) -> None:
        """Drop workspace-scoped generation cache: new/changed/
        removed material makes it stale. Document-scoped payloads
        for other documents stay valid. Mirrors the Postgres
        transaction-side invalidation."""
        self.generated = {
            k: v for k, v in self.generated.items()
            if not (k[0] == workspace_id and k[1] is None)}

    # -- lifecycle ---------------------------------------------------------
    # No seeding: subjects are created by signed-in users only.
    # Startup never creates workspaces.

    @_locked
    def counts(self, owner_id: str | None = None) -> dict:
        visible = {ws_id for ws_id, ws in self.workspaces.items()
                   if self._visible_to(ws, owner_id)}
        # Ready-only: a processing/failed document is not study
        # material yet (or ever), so it must not inflate totals.
        ready_docs = {d["id"] for d in self.documents.values()
                      if d["workspace_id"] in visible
                      and d.get("status", "ready") == "ready"}
        return {"workspaces": len(visible),
                "documents": len(ready_docs),
                "chunks": sum(1 for c in self.chunks.values()
                              if c["document_id"] in ready_docs)}

    # -- workspaces --------------------------------------------------------
    @staticmethod
    def _visible_to(ws: dict, owner_id: str | None) -> bool:
        # Only the verified owner sees a workspace. Anonymous
        # callers (owner_id None: no/invalid token, or accounts
        # disabled) see nothing, and unowned rows (owner_id IS
        # NULL, left over from before accounts) are visible to
        # nobody — omitting the token must never widen access.
        return (owner_id is not None
                and ws.get("owner_id") == owner_id)

    def _workspace_visible(self, workspace_id: str,
                           owner_id: str | None) -> bool:
        ws = self.workspaces.get(workspace_id)
        return ws is not None and self._visible_to(ws, owner_id)

    @_locked
    def list_workspaces(self, owner_id: str | None = None) -> list[dict]:
        return [ws for ws in self.workspaces.values()
                if self._visible_to(ws, owner_id)]

    @_locked
    def create_workspace(self, name: str, description: str,
                         owner_id: str | None = None,
                         exam_date: str | None = None) -> dict:
        wid = self._next_id("ws")
        ws = {"id": wid, "name": name, "description": description,
              "owner_id": owner_id, "exam_date": exam_date}
        self.workspaces[wid] = ws
        return ws

    @_locked
    def update_workspace(self, workspace_id: str, fields: dict,
                         owner_id: str | None = None) -> dict | None:
        ws = self.get_workspace(workspace_id, owner_id)
        if ws is None:
            return None
        for key in ("name", "description", "exam_date"):
            if key in fields:
                ws[key] = fields[key]
        return ws

    @_locked
    def get_workspace(self, workspace_id: str,
                      owner_id: str | None = None) -> dict | None:
        ws = self.workspaces.get(workspace_id)
        if ws is None or not self._visible_to(ws, owner_id):
            return None
        return ws

    @_locked
    def delete_workspace(self, workspace_id: str,
                         owner_id: str | None = None) -> bool:
        if self.get_workspace(workspace_id, owner_id) is None:
            return False
        del self.workspaces[workspace_id]
        self.chunks = {c: ch for c, ch in self.chunks.items()
                       if ch["workspace_id"] != workspace_id}
        self.documents = {d: doc for d, doc in self.documents.items()
                          if doc["workspace_id"] != workspace_id}
        self.flashcards = {f: card for f, card in self.flashcards.items()
                           if card["workspace_id"] != workspace_id}
        self.generated = {k: v for k, v in self.generated.items()
                          if k[0] != workspace_id}
        return True

    # -- documents and chunks ----------------------------------------------
    @_locked
    def create_document(self, workspace_id: str, filename: str, pages: int,
                        chunks: list[dict], extractor: str = "pypdf",
                        pages_needing_ocr: int = 0,
                        status: str = "ready",
                        error: str | None = None,
                        warning: str | None = None) -> dict:
        doc_id = self._next_id("doc")
        # Two passes: parents first so child chunks can be linked to
        # the parent id assigned here (parent-child retrieval).
        ref_to_id: dict[str, str] = {}
        ordered = sorted(chunks, key=lambda c: bool(c.get("parent_ref")))
        for chunk in ordered:
            cid = self._next_id("chunk")
            if chunk.get("ref"):
                ref_to_id[chunk["ref"]] = cid
            parent_id = None
            if chunk.get("parent_ref"):
                parent_id = ref_to_id.get(chunk["parent_ref"])
            self.chunks[cid] = {
                "id": cid, "document_id": doc_id, "workspace_id": workspace_id,
                "filename": filename, "page": chunk["page"],
                "index": chunk["index"], "text": chunk["text"],
                "section": chunk.get("section", ""),
                "embedding": chunk.get("embedding"),
                "parent_id": parent_id,
            }
        now = datetime.now(timezone.utc).isoformat()
        doc = {"id": doc_id, "workspace_id": workspace_id, "filename": filename,
               "pages": pages, "chunk_count": len(chunks),
               "extractor": extractor,
               "pages_needing_ocr": pages_needing_ocr,
               "status": status, "error": error, "warning": warning,
               "processing_started_at": (
                   now if status == "processing" else None),
               "created_at": now}
        self.documents[doc_id] = doc
        self._invalidate_workspace_cache(workspace_id)
        return self._with_embedding_counts(doc)

    @_locked
    def update_document_status(self, document_id: str, status: str,
                               error: str | None = None,
                               warning: str | None = None,
                               expected_status: str = "processing"
                               ) -> dict | None:
        doc = self.documents.get(document_id)
        if doc is None or doc.get("status", "ready") != expected_status:
            return None
        doc["status"] = status
        doc["error"] = error
        doc["warning"] = warning
        if status == "ready":
            # Material just became visible; anything generated
            # while it processed is stale.
            self._invalidate_workspace_cache(doc["workspace_id"])
        if status == "processing":
            # Fresh stale-sweep window for this attempt: retrying
            # an old failed document must not be swept instantly
            # because created_at is ancient.
            doc["processing_started_at"] = datetime.now(
                timezone.utc).isoformat()
        return self._with_embedding_counts(doc)

    def _with_embedding_counts(self, doc: dict) -> dict:
        """Document dict plus searchable/embedded chunk counts.
        Searchable = child chunks, plus parents with no children
        (the same definition ingestion embeds)."""
        chunks = [c for c in self.chunks.values()
                  if c["document_id"] == doc["id"]]
        parents = {c.get("parent_id") for c in chunks
                   if c.get("parent_id")}
        searchable = [c for c in chunks
                      if c.get("parent_id") or c["id"] not in parents]
        return {**doc, "searchable_chunks": len(searchable),
                "embedded_chunks": sum(
                    1 for c in searchable if c.get("embedding"))}

    @_locked
    def get_document_chunks(self, document_id: str) -> list[dict]:
        # Internal: the background ingest job reads a processing
        # document's chunks before they become visible to anyone.
        chunks = [dict(c) for c in self.chunks.values()
                  if c["document_id"] == document_id]
        chunks.sort(key=lambda c: (c["page"], c["index"],
                                   bool(c.get("parent_id"))))
        return chunks

    @_locked
    def set_chunk_embeddings(self, pairs: list[tuple]) -> None:
        for chunk_id, vector in pairs:
            chunk = self.chunks.get(chunk_id)
            if chunk is not None:
                chunk["embedding"] = (list(vector)
                                      if vector is not None else None)

    @_locked
    def get_chunk(self, chunk_id: str,
                  owner_id: str | None = None) -> dict | None:
        chunk = self.chunks.get(chunk_id)
        if chunk is None or not self._workspace_visible(
                chunk["workspace_id"], owner_id):
            return None
        if not self._document_ready(chunk["document_id"]):
            return None
        return dict(chunk)

    def _document_ready(self, document_id: str) -> bool:
        doc = self.documents.get(document_id)
        return doc is not None and doc.get("status", "ready") == "ready"

    def _mark_stale_processing(self, docs: list[dict]) -> None:
        """Heal documents whose background ingest job never finished
        (process restarted mid-ingest): still "processing" more than
        STALE_PROCESSING_AFTER after the current attempt started
        (created_at for rows predating processing_started_at)
        means interrupted."""
        cutoff = datetime.now(timezone.utc) - STALE_PROCESSING_AFTER
        for doc in docs:
            if doc.get("status") != "processing":
                continue
            created = (doc.get("processing_started_at")
                       or doc.get("created_at"))
            if not created:
                continue
            try:
                created_at = datetime.fromisoformat(
                    str(created).replace("Z", "+00:00"))
            except ValueError:
                continue
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            if created_at < cutoff:
                doc["status"] = "failed"
                doc["error"] = STALE_PROCESSING_ERROR

    @_locked
    def list_documents(self, workspace_id: str | None = None,
                       owner_id: str | None = None) -> list[dict]:
        # Every status is listed (owner-scoped as always) so the
        # owner sees processing/failed documents; only their chunks
        # are hidden until ready.
        docs = [d for d in self.documents.values()
                if self._workspace_visible(d["workspace_id"], owner_id)]
        if workspace_id:
            docs = [d for d in docs if d["workspace_id"] == workspace_id]
        self._mark_stale_processing(docs)
        return [self._with_embedding_counts(d) for d in docs]

    @_locked
    def get_document(self, document_id: str,
                     owner_id: str | None = None) -> dict | None:
        doc = self.documents.get(document_id)
        if doc is None or not self._workspace_visible(
                doc["workspace_id"], owner_id):
            return None
        self._mark_stale_processing([doc])
        return self._with_embedding_counts(doc)

    @_locked
    def delete_document(self, document_id: str,
                        owner_id: str | None = None) -> bool:
        doc = self.documents.get(document_id)
        if doc is None:
            return False
        if self.get_workspace(doc["workspace_id"], owner_id) is None:
            return False
        del self.documents[document_id]
        self.chunks = {c: ch for c, ch in self.chunks.items()
                       if ch["document_id"] != document_id}
        self.flashcards = {f: card for f, card in self.flashcards.items()
                           if card.get("document_id") != document_id}
        self.generated = {k: v for k, v in self.generated.items()
                          if k[1] != document_id}
        self._invalidate_workspace_cache(doc["workspace_id"])
        return True

    @_locked
    def list_chunks(self, workspace_id: str | None = None,
                    owner_id: str | None = None,
                    searchable_only: bool = False,
                    include_embeddings: bool = True,
                    document_id: str | None = None) -> list[dict]:
        # Ready documents only: processing/failed chunks are
        # invisible to chat, generation and every other reader.
        chunks = [dict(c) for c in self.chunks.values()
                  if self._workspace_visible(c["workspace_id"], owner_id)
                  and self._document_ready(c["document_id"])]
        if workspace_id:
            chunks = [c for c in chunks if c["workspace_id"] == workspace_id]
        if document_id:
            chunks = [c for c in chunks if c["document_id"] == document_id]
        if searchable_only:
            parents = {c.get("parent_id") for c in chunks
                       if c.get("parent_id")}
            chunks = [c for c in chunks
                      if c.get("parent_id") or c["id"] not in parents]
        if not include_embeddings:
            for chunk in chunks:
                chunk["embedding"] = None
        return chunks

    def count_ready_chunks(self, workspace_id: str | None = None,
                           owner_id: str | None = None) -> int:
        return len(self.list_chunks(workspace_id, owner_id=owner_id))

    @_locked
    def get_chunks_by_ids(self, chunk_ids: list[str],
                          owner_id: str | None = None) -> list[dict]:
        """Batch fetch by id (parent-context expansion), same
        owner + ready scoping as get_chunk, no embeddings."""
        wanted = set(chunk_ids)
        return [{**dict(c), "embedding": None}
                for c in self.chunks.values()
                if c["id"] in wanted
                and self._workspace_visible(c["workspace_id"], owner_id)
                and self._document_ready(c["document_id"])]

    # -- vector search -------------------------------------------------------
    @_locked
    def search_by_embedding(self, embedding: list[float],
                            workspace_id: str | None,
                            top_k: int = 4,
                            owner_id: str | None = None,
                            searchable_only: bool = False) -> list[dict]:
        candidates = [dict(c) for c in
                      self.list_chunks(
                          workspace_id, owner_id=owner_id,
                          searchable_only=searchable_only)
                      if c.get("embedding")]
        for chunk in candidates:
            chunk["similarity"] = _cosine(embedding, chunk["embedding"])
        candidates.sort(key=lambda c: c["similarity"], reverse=True)
        return candidates[:top_k]

    # -- keyword search --------------------------------------------------------
    @_locked
    def search_by_keyword(self, question: str,
                          workspace_id: str | None,
                          top_k: int = 20,
                          owner_id: str | None = None,
                          searchable_only: bool = False) -> list[dict]:
        import re

        from ..services.rag import _terms, keyword_score

        terms = _terms(question)
        hits = []
        for chunk in self.list_chunks(
                workspace_id, owner_id=owner_id,
                searchable_only=searchable_only):
            score = keyword_score(terms, chunk["text"])
            if score > 0:
                chunk = dict(chunk)
                chunk["keyword_score"] = score
                hits.append(chunk)
        hits.sort(key=lambda c: c["keyword_score"], reverse=True)
        return hits[:top_k]

    # -- flashcards ------------------------------------------------------
    @_locked
    def save_flashcards(self, workspace_id: str,
                        document_id: str | None,
                        cards: list[dict]) -> list[dict]:
        from ..services.scheduling import new_card_state

        saved = []
        for card in cards:
            fid = self._next_id("card")
            record = {"id": fid, "workspace_id": workspace_id,
                      "document_id": document_id,
                      "front": card["front"], "back": card["back"],
                      **new_card_state()}
            self.flashcards[fid] = record
            saved.append(dict(record))
        return saved

    @_locked
    def list_due_flashcards(self, workspace_id: str | None = None,
                            document_id: str | None = None,
                            now: str | None = None,
                            owner_id: str | None = None) -> list[dict]:
        from ..services.srs import now_utc

        cutoff = now or now_utc().isoformat()
        due = [dict(c) for c in self.flashcards.values()
               if self._workspace_visible(c["workspace_id"], owner_id)
               and c["due_at"] <= cutoff
               and (workspace_id is None or c["workspace_id"] == workspace_id)
               and (document_id is None or c["document_id"] == document_id)]
        due.sort(key=lambda c: c["due_at"])
        return due

    @_locked
    def get_flashcard(self, flashcard_id: str,
                      owner_id: str | None = None) -> dict | None:
        card = self.flashcards.get(flashcard_id)
        if card is None or not self._workspace_visible(
                card["workspace_id"], owner_id):
            return None
        return dict(card)

    @_locked
    def delete_flashcard(self, flashcard_id: str,
                         owner_id: str | None = None) -> bool:
        card = self.flashcards.get(flashcard_id)
        if card is None:
            return False
        if self.get_workspace(card["workspace_id"], owner_id) is None:
            return False
        del self.flashcards[flashcard_id]
        return True

    @_locked
    def list_flashcards(self, workspace_id: str | None = None,
                        owner_id: str | None = None) -> list[dict]:
        cards = [dict(c) for c in self.flashcards.values()
                 if self._workspace_visible(c["workspace_id"], owner_id)
                 and (workspace_id is None
                      or c["workspace_id"] == workspace_id)]
        cards.sort(key=lambda c: c["due_at"])
        return cards

    @_locked
    def update_flashcard_review(self, flashcard_id: str,
                                state: dict,
                                owner_id: str | None = None) -> dict | None:
        card = self.flashcards.get(flashcard_id)
        if card is None or not self._workspace_visible(
                card["workspace_id"], owner_id):
            return None
        card.update({k: state[k] for k in
                     ("ease_factor", "interval_days", "repetitions",
                      "due_at", "fsrs_stability", "fsrs_difficulty",
                      "last_review_at") if k in state})
        return dict(card)

    # -- generation cache --------------------------------------------------
    @_locked
    def get_generated(self, workspace_id: str, document_id: str | None,
                      kind: str, count: int,
                      owner_id: str | None = None) -> dict | None:
        if not self._workspace_visible(workspace_id, owner_id):
            return None
        payload = self.generated.get((workspace_id, document_id, kind, count))
        return dict(payload) if payload else None

    @_locked
    def save_generated(self, workspace_id: str, document_id: str | None,
                       kind: str, count: int, payload: dict,
                       owner_id: str | None = None) -> None:
        if not self._workspace_visible(workspace_id, owner_id):
            return
        key = (workspace_id, document_id, kind, count)
        # Re-insert so insertion order tracks recency: replacing
        # an existing key in place would leave latest_generated
        # returning an older payload as "most recent".
        self.generated.pop(key, None)
        self.generated[key] = dict(payload)

    @_locked
    def invalidate_generated(self, workspace_id: str,
                             document_id: str | None = None,
                             owner_id: str | None = None) -> int:
        if not self._workspace_visible(workspace_id, owner_id):
            return 0
        before = len(self.generated)
        self.generated = {
            k: v for k, v in self.generated.items()
            if not (k[0] == workspace_id
                    and (k[1] is None or k[1] == document_id))}
        return before - len(self.generated)

    @_locked
    def latest_generated(self, workspace_id: str,
                         kind: str,
                         owner_id: str | None = None) -> dict | None:
        if not self._workspace_visible(workspace_id, owner_id):
            return None
        # dict order is insertion order, so the last matching entry
        # is the most recently first-stored payload of this kind
        found = None
        for (ws, _doc, k, _count), payload in self.generated.items():
            if ws == workspace_id and k == kind:
                found = payload
        return dict(found) if found else None
