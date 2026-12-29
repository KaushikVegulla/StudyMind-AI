"""In-memory repository: zero-setup backend for local runs and tests."""
from __future__ import annotations

import itertools
import math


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
        self._ids = itertools.count(1)
        self.workspaces: dict[str, dict] = {}
        self.documents: dict[str, dict] = {}
        self.chunks: dict[str, dict] = {}
        self.flashcards: dict[str, dict] = {}
        self.generated: dict[tuple, dict] = {}

    def _next_id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids)}"

    # -- lifecycle ---------------------------------------------------------
    def seed_if_empty(self) -> None:
        if self.workspaces:
            return
        for name, desc in [
            ("Data Structures", "Data Structures with Competitive Coding - Sem 3"),
            ("Databases", "Relational and Distributed Databases - Sem 3"),
            ("Cloud", "Cloud Practitioner AWS notes"),
        ]:
            self.create_workspace(name, desc)

    def counts(self, owner_id: str | None = None) -> dict:
        visible = {ws_id for ws_id, ws in self.workspaces.items()
                   if self._visible_to(ws, owner_id)}
        return {"workspaces": len(visible),
                "documents": sum(1 for d in self.documents.values()
                                 if d["workspace_id"] in visible),
                "chunks": sum(1 for c in self.chunks.values()
                              if c["workspace_id"] in visible)}

    # -- workspaces --------------------------------------------------------
    @staticmethod
    def _visible_to(ws: dict, owner_id: str | None) -> bool:
        # Anonymous callers (owner_id None: no/invalid token, or
        # accounts disabled) see ONLY legacy unowned workspaces.
        # A signed-in caller sees their own plus the unowned ones.
        # Another user's workspace is hidden from both — omitting
        # the token must never widen access.
        return (ws.get("owner_id") is None
                or ws.get("owner_id") == owner_id)

    def _workspace_visible(self, workspace_id: str,
                           owner_id: str | None) -> bool:
        ws = self.workspaces.get(workspace_id)
        return ws is not None and self._visible_to(ws, owner_id)

    def list_workspaces(self, owner_id: str | None = None) -> list[dict]:
        return [ws for ws in self.workspaces.values()
                if self._visible_to(ws, owner_id)]

    def create_workspace(self, name: str, description: str,
                         owner_id: str | None = None,
                         exam_date: str | None = None) -> dict:
        wid = self._next_id("ws")
        ws = {"id": wid, "name": name, "description": description,
              "owner_id": owner_id, "exam_date": exam_date}
        self.workspaces[wid] = ws
        return ws

    def update_workspace(self, workspace_id: str, fields: dict,
                         owner_id: str | None = None) -> dict | None:
        ws = self.get_workspace(workspace_id, owner_id)
        if ws is None:
            return None
        for key in ("name", "description", "exam_date"):
            if key in fields:
                ws[key] = fields[key]
        return ws

    def get_workspace(self, workspace_id: str,
                      owner_id: str | None = None) -> dict | None:
        ws = self.workspaces.get(workspace_id)
        if ws is None or not self._visible_to(ws, owner_id):
            return None
        return ws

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
    def create_document(self, workspace_id: str, filename: str, pages: int,
                        chunks: list[dict], extractor: str = "pypdf",
                        pages_needing_ocr: int = 0) -> dict:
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
        doc = {"id": doc_id, "workspace_id": workspace_id, "filename": filename,
               "pages": pages, "chunk_count": len(chunks),
               "extractor": extractor,
               "pages_needing_ocr": pages_needing_ocr}
        self.documents[doc_id] = doc
        return doc

    def get_chunk(self, chunk_id: str,
                  owner_id: str | None = None) -> dict | None:
        chunk = self.chunks.get(chunk_id)
        if chunk is None or not self._workspace_visible(
                chunk["workspace_id"], owner_id):
            return None
        return dict(chunk)

    def list_documents(self, workspace_id: str | None = None,
                       owner_id: str | None = None) -> list[dict]:
        docs = [d for d in self.documents.values()
                if self._workspace_visible(d["workspace_id"], owner_id)]
        if workspace_id:
            docs = [d for d in docs if d["workspace_id"] == workspace_id]
        return docs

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
        return True

    def list_chunks(self, workspace_id: str | None = None,
                    owner_id: str | None = None) -> list[dict]:
        chunks = [c for c in self.chunks.values()
                  if self._workspace_visible(c["workspace_id"], owner_id)]
        if workspace_id:
            chunks = [c for c in chunks if c["workspace_id"] == workspace_id]
        return chunks

    # -- vector search -------------------------------------------------------
    def search_by_embedding(self, embedding: list[float],
                            workspace_id: str | None,
                            top_k: int = 4,
                            owner_id: str | None = None) -> list[dict]:
        candidates = [dict(c) for c in
                      self.list_chunks(workspace_id, owner_id=owner_id)
                      if c.get("embedding")]
        for chunk in candidates:
            chunk["similarity"] = _cosine(embedding, chunk["embedding"])
        candidates.sort(key=lambda c: c["similarity"], reverse=True)
        return candidates[:top_k]

    # -- keyword search --------------------------------------------------------
    def search_by_keyword(self, question: str,
                          workspace_id: str | None,
                          top_k: int = 20,
                          owner_id: str | None = None) -> list[dict]:
        import re

        from ..services.rag import _terms, keyword_score

        terms = _terms(question)
        hits = []
        for chunk in self.list_chunks(workspace_id, owner_id=owner_id):
            score = keyword_score(terms, chunk["text"])
            if score > 0:
                chunk = dict(chunk)
                chunk["keyword_score"] = score
                hits.append(chunk)
        hits.sort(key=lambda c: c["keyword_score"], reverse=True)
        return hits[:top_k]

    # -- flashcards ------------------------------------------------------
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

    def get_flashcard(self, flashcard_id: str,
                      owner_id: str | None = None) -> dict | None:
        card = self.flashcards.get(flashcard_id)
        if card is None or not self._workspace_visible(
                card["workspace_id"], owner_id):
            return None
        return dict(card)

    def delete_flashcard(self, flashcard_id: str,
                         owner_id: str | None = None) -> bool:
        card = self.flashcards.get(flashcard_id)
        if card is None:
            return False
        if self.get_workspace(card["workspace_id"], owner_id) is None:
            return False
        del self.flashcards[flashcard_id]
        return True

    def list_flashcards(self, workspace_id: str | None = None,
                        owner_id: str | None = None) -> list[dict]:
        cards = [dict(c) for c in self.flashcards.values()
                 if self._workspace_visible(c["workspace_id"], owner_id)
                 and (workspace_id is None
                      or c["workspace_id"] == workspace_id)]
        cards.sort(key=lambda c: c["due_at"])
        return cards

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
    def get_generated(self, workspace_id: str, document_id: str | None,
                      kind: str, count: int,
                      owner_id: str | None = None) -> dict | None:
        if not self._workspace_visible(workspace_id, owner_id):
            return None
        payload = self.generated.get((workspace_id, document_id, kind, count))
        return dict(payload) if payload else None

    def save_generated(self, workspace_id: str, document_id: str | None,
                       kind: str, count: int, payload: dict,
                       owner_id: str | None = None) -> None:
        if not self._workspace_visible(workspace_id, owner_id):
            return
        self.generated[(workspace_id, document_id, kind, count)] = dict(payload)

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
