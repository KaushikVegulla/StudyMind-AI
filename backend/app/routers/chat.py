from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, HTTPException

from ..repositories import get_repository
from ..services import llm, rag
from ..services.auth import current_user_id

router = APIRouter(prefix="/chat", tags=["chat"])

# Whole Ask budget inside the client's 120s deadline: retrieval +
# HyDE + answer share it. On expiry generate_answer returns None
# and the labelled extractive scaffold answers with citations
# instead of the client timing out with nothing. (Generation
# routes got this in PR #32; chat was left unbounded — 3 models
# x 30s x retries + provider fallback could exceed 120s alone.)
ASK_DEADLINE_SECONDS = 85.0
HYDE_DEADLINE_SECONDS = 15.0


class AskIn(BaseModel):
    question: str = Field(min_length=1)
    workspace_id: str | None = None
    style: Literal["concise", "standard", "exam", "socratic"] = "standard"
    # HyDE (hypothetical document embeddings): opt-in, default off.
    # When on, the vector search embeds a short LLM-written
    # hypothetical answer instead of the raw question; any failure
    # falls back to normal retrieval. See services/rag.py.
    hyde: bool = False


@router.post("/ask")
def ask(body: AskIn, user_id: str | None = Depends(current_user_id)):
    started = time.monotonic()
    repo = get_repository()
    # Asking inside a workspace the caller cannot see gets the same
    # 404 as everywhere else — for anonymous callers too (they
    # see no workspaces). Retrieval is owner-scoped as well,
    # so workspace_id=None cannot leak chunks across owners.
    if body.workspace_id and not repo.get_workspace(
            body.workspace_id, owner_id=user_id):
        raise HTTPException(404, "Workspace not found")
    chunks, retrieval_mode = rag.retrieve(
        body.question, body.workspace_id, repo, hyde=body.hyde,
        owner_id=user_id, hyde_deadline_seconds=HYDE_DEADLINE_SECONDS)
    if not chunks:
        return {
            "answer": "I could not find this in your uploaded material. "
                      "Upload notes that cover this topic, or rephrase the question.",
            "citations": [], "mode": "no_match",
            "retrieval": retrieval_mode, "style": body.style,
            "hyde": body.hyde,
        }
    # Source labels [S1], [S2] are assigned here by code, in the same
    # order the prompt shows them, so the citations returned to the
    # client always match the labels the model was told to cite.
    chunks = rag.assign_source_ids(chunks)
    citations = [rag.citation_for(c) for c in chunks]
    remaining = ASK_DEADLINE_SECONDS - (time.monotonic() - started)
    answer = llm.generate_answer(
        body.question, chunks, style=body.style,
        deadline_seconds=max(remaining, 0.0)) if remaining > 5 else None
    if answer:
        return {"answer": answer, "citations": citations, "mode": "llm",
                "retrieval": retrieval_mode, "style": body.style,
                "hyde": body.hyde}
    # Parent context, not the small child snippet: the fallback is
    # the answer the student reads, so it gets the same full
    # passage the LLM prompt would have seen (Wave 0).
    extractive = "From your notes: " + " ".join(
        c.get("context_text") or c["text"] for c in chunks[:2])
    return {"answer": extractive, "citations": citations,
            "mode": "extractive_scaffold", "retrieval": retrieval_mode,
            "style": body.style, "hyde": body.hyde}
