"""Retrieval: find the chunks a question should be answered from.

Batch 1 pipeline (research report 2026-11-19):

1. **Hybrid search.** Vector similarity and keyword ranking each
   produce a candidate pool, fused with Reciprocal Rank Fusion
   (``rrf_k = 50``). Hybrid beats either signal alone because exact
   terms (names, formulas, code) are where pure vector search fails.
2. **Refusal threshold.** If the best candidate is too weak (vector
   similarity below ``MIN_SIMILARITY`` and no keyword overlap), the
   question is refused with no LLM call, instead of answering from
   unrelated notes.
3. **Reranking.** The fused pool is reranked down to ``top_k`` with a
   local cross-encoder when FlashRank is installed (see rerank.py).
4. **Code-assigned citations.** Sources are labelled ``[S1]``, ``[S2]``
   by this code, never by the LLM. The prompt instructs the model to
   cite only those labels, so a page number in an answer always came
   from stored chunk metadata.

Modes returned: ``hybrid``, ``vector`` or ``keyword``, naming the
signals that actually contributed. The chat response labels the mode.

Parent-child retrieval: ingestion also stores small child chunks
linked to each parent chunk (see chunking.py). When enabled
(``PARENT_CHILD_RETRIEVAL``, default on), the search pools keep only
child chunks — plus any chunk that has no children, so older or
flag-off corpora still work. A matched child contributes its parent's
full text to the prompt as ``context_text``; the citation still names
the child's document, page and section. The fused pool is deduped
by ``parent_id`` before the ``top_k`` cutoff, so no two citations
point at the same parent passage.

HyDE (hypothetical document embeddings) is opt-in per request and
off by default: when on, an LLM writes a short hypothetical answer,
that text is embedded **instead of** the raw question for the vector
pool (the keyword pool always uses the raw question), and retrieval
proceeds as usual. Any HyDE failure — no LLM, an error, empty output —
falls back silently to normal retrieval.
"""
from __future__ import annotations

import os
import re

from . import embeddings, rerank

RRF_K = 50
POOL_SIZE = 20
MIN_SIMILARITY = 0.20


def parent_child_enabled() -> bool:
    """Parent-child retrieval flag (env PARENT_CHILD_RETRIEVAL,
    default on; "0"/"false"/"no"/"off" disable it)."""
    value = (os.getenv("PARENT_CHILD_RETRIEVAL") or "on").strip().lower()
    return value not in ("0", "false", "no", "off")


def searchable_only(chunks: list[dict]) -> list[dict]:
    """Drop parent chunks that have children: the children represent
    them in search and generation. Chunks without children (older
    corpora, flag-off ingests) are kept as-is."""
    parents_with_children = {c.get("parent_id") for c in chunks
                             if c.get("parent_id")}
    if not parents_with_children:
        return list(chunks)
    return [c for c in chunks
            if c.get("parent_id") or c.get("id") not in parents_with_children]

_STOPWORDS = {
    "what", "is", "the", "a", "an", "of", "in", "on", "how", "does",
    "do", "explain", "define", "are", "was", "were", "and", "or", "to",
    "for", "with", "why", "when", "which", "who", "it", "this", "that",
}


def _terms(question: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", question.lower())
    return {w for w in words if w not in _STOPWORDS} or set(words)


def keyword_score(question_terms: set[str], text: str) -> int:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    return len(question_terms & words)


def _searchable_hits(hits: list[dict],
                     all_chunks: list[dict]) -> list[dict]:
    """Drop parent chunks that have children (the children
    represent them in search)."""
    parents_with_children = {c.get("parent_id") for c in all_chunks
                             if c.get("parent_id")}
    if not parents_with_children:
        return hits
    return [h for h in hits
            if h.get("parent_id")
            or h.get("id") not in parents_with_children]


def _keyword_ranked(question: str, workspace_id: str | None, repo,
                    pool: int,
                    owner_id: str | None = None) -> list[dict]:
    """Keyword pool from the repository search (Postgres tsvector
    OR-terms, in-memory any-term scoring — same semantics), with
    parent filtering pushed into the repository query
    (searchable_only) so parents cannot fill the pool and then be
    dropped, and no full-chunk scan runs per question.

    Only if the repository search itself fails (database hiccup)
    does this fall back to ranking chunks in Python — degraded
    retrieval beats a 500, and that path is the exception, not
    the per-question norm it used to be."""
    searchable = parent_child_enabled()
    search = getattr(repo, "search_by_keyword", None)
    if callable(search):
        try:
            return search(question, workspace_id, top_k=pool,
                          owner_id=owner_id,
                          searchable_only=searchable)
        except TypeError:
            # A repository without the searchable_only parameter
            # (older fake): call it plainly and filter parents here.
            hits = search(question, workspace_id, top_k=pool,
                          owner_id=owner_id)
            if searchable:
                all_chunks = repo.list_chunks(
                    workspace_id, owner_id=owner_id)
                hits = _searchable_hits(hits, all_chunks)
            return hits
        except Exception:
            pass  # fall through to the Python ranking below
    terms = _terms(question)
    candidates = repo.list_chunks(workspace_id, owner_id=owner_id,
                                  searchable_only=searchable)
    ranked = sorted(candidates,
                    key=lambda c: keyword_score(terms, c["text"]),
                    reverse=True)
    hits = []
    for chunk in ranked:
        if len(hits) >= pool:
            break
        score = keyword_score(terms, chunk["text"])
        if score <= 0:
            break
        chunk = dict(chunk)
        chunk["keyword_score"] = score
        hits.append(chunk)
    return hits


def _rrf_fuse(pools: list[list[dict]]) -> list[dict]:
    """Reciprocal Rank Fusion over ranked pools, keyed by chunk id
    (falling back to document/page/index identity)."""
    fused: dict[str, dict] = {}
    scores: dict[str, float] = {}
    for pool in pools:
        for rank, chunk in enumerate(pool):
            key = str(chunk.get("id") or
                      f"{chunk.get('document_id')}:{chunk['page']}:{chunk['index']}")
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
            if key not in fused:
                fused[key] = dict(chunk)
            else:
                for field in ("similarity", "keyword_score"):
                    if chunk.get(field) is not None:
                        fused[key][field] = chunk[field]
    ordered = sorted(fused.values(),
                     key=lambda c: scores[str(c.get("id") or
                        f"{c.get('document_id')}:{c['page']}:{c['index']}")],
                     reverse=True)
    for chunk in ordered:
        key = str(chunk.get("id") or
                  f"{chunk.get('document_id')}:{chunk['page']}:{chunk['index']}")
        chunk["rrf_score"] = round(scores[key], 6)
    return ordered


def dedupe_by_parent(chunks: list[dict]) -> list[dict]:
    """Keep only the best-ranked chunk per parent, preserving order.

    Input must already be ranked best-first (RRF order). Children of
    one parent all expand to the same parent ``context_text`` and
    cite the same page/section, so letting several into ``top_k``
    wastes citation slots on duplicates (a DOCX is all page 1, so
    document+page cannot tell them apart). Childless chunks key on
    their own id. Runs BEFORE the top_k cutoff (rerank), so slots
    freed by duplicates go to the next distinct parents instead of
    shrinking the result."""
    seen: set[str] = set()
    kept: list[dict] = []
    for chunk in chunks:
        key = str(chunk.get("parent_id") or chunk.get("id") or
                  f"{chunk.get('document_id')}:{chunk.get('page')}:"
                  f"{chunk.get('index')}")
        if key in seen:
            continue
        seen.add(key)
        kept.append(chunk)
    return kept


def _hypothetical_answer(question: str,
                         deadline_seconds: float | None = 15.0) -> str | None:
    """HyDE: ask the LLM for a short hypothetical answer to embed.
    None when no LLM is configured or anything goes wrong — HyDE must
    never break retrieval."""
    try:
        from . import llm

        if llm.configured_provider() is None:
            return None
        text = llm.generate_text(
            "Write a short, factual paragraph that could answer this "
            "question in a student's course notes. Do not say you are "
            "guessing; just write the paragraph.\n\n"
            f"Question: {question}",
            deadline_seconds=deadline_seconds)
        return text.strip() if text and text.strip() else None
    except Exception:
        return None


def retrieve(question: str, workspace_id: str | None, repo,
             top_k: int = 4, pool_size: int = POOL_SIZE,
             hyde: bool = False,
             owner_id: str | None = None,
             hyde_deadline_seconds: float | None = 15.0) -> tuple[list[dict], str]:
    """Return (chunks, mode). An empty list means: refuse, do not
    answer. Mode is 'hybrid', 'vector' or 'keyword'.

    With ``hyde=True`` the vector pool is built from the embedding of
    a hypothetical answer instead of the raw question (see the module
    docstring); the keyword pool always uses the raw question.

    ``owner_id`` scopes every pool to workspaces visible to the
    caller (None = anonymous = nothing visible), so an unscoped
    question can never retrieve another tenant's chunks."""
    vector_hits: list[dict] = []
    if embeddings.embeddings_available():
        try:
            query_text = question
            if hyde:
                hypothetical = _hypothetical_answer(
                    question, deadline_seconds=hyde_deadline_seconds)
                if hypothetical:
                    query_text = hypothetical
            query_embedding = embeddings.embed_query(query_text)
            vector_hits = repo.search_by_embedding(
                query_embedding, workspace_id, top_k=pool_size,
                owner_id=owner_id,
                searchable_only=parent_child_enabled())
        except RuntimeError:
            vector_hits = []
    keyword_hits = _keyword_ranked(question, workspace_id, repo,
                                   pool_size, owner_id=owner_id)

    # Parent filtering already happened inside both repository
    # searches (searchable_only); no list_chunks scan here.

    # Refusal threshold: weak vector matches with no keyword support
    # are not evidence. Drop them before fusion.
    if vector_hits:
        best_sim = max((h.get("similarity") or 0.0) for h in vector_hits)
        if best_sim < MIN_SIMILARITY and not keyword_hits:
            return [], "below_threshold"
        vector_hits = [h for h in vector_hits
                       if (h.get("similarity") or 0.0) >= MIN_SIMILARITY
                       or keyword_hits]
    if not vector_hits and not keyword_hits:
        return [], "keyword"

    if vector_hits and keyword_hits:
        mode = "hybrid"
    elif vector_hits:
        mode = "vector"
    else:
        mode = "keyword"

    fused = _rrf_fuse([p for p in (vector_hits, keyword_hits) if p])
    # One slot per parent: dedupe before the top_k cutoff so
    # duplicate children cannot crowd distinct parents out of the
    # citations (Wave 0 citation quality).
    fused = dedupe_by_parent(fused)
    reranked, rerank_mode = rerank.rerank(question, fused, top_k=top_k)
    if rerank_mode == "flashrank":
        mode = f"{mode}+rerank"
    if parent_child_enabled():
        # Matched children answer with their parent's full text; the
        # citation metadata stays the child's (see citation_for).
        # One batch fetch for every parent, not one query per chunk.
        parent_ids = [c["parent_id"] for c in reranked
                      if c.get("parent_id")]
        parents = {}
        if parent_ids:
            try:
                parents = {c["id"]: c for c in repo.get_chunks_by_ids(
                    parent_ids, owner_id=owner_id)}
            except Exception:
                parents = {}
        expanded = []
        for chunk in reranked:
            chunk = dict(chunk)
            parent = parents.get(chunk.get("parent_id"))
            if parent:
                chunk["context_text"] = parent["text"]
            expanded.append(chunk)
        reranked = expanded
    return reranked, mode


def assign_source_ids(chunks: list[dict]) -> list[dict]:
    """Label chunks [S1], [S2], ... in retrieval order. Code assigns
    these, never the LLM, so citations cannot be invented."""
    labelled = []
    for i, chunk in enumerate(chunks, start=1):
        chunk = dict(chunk)
        chunk["source_id"] = f"S{i}"
        labelled.append(chunk)
    return labelled


def citation_for(chunk: dict) -> dict:
    return {
        "source_id": chunk.get("source_id"),
        "document": chunk.get("filename", "unknown"),
        "page": chunk["page"],
        "chunk_index": chunk["index"],
        "section": chunk.get("section", ""),
        "text": chunk["text"][:300],
    }


ANSWER_STYLES = ("concise", "standard", "exam", "socratic")

_STYLE_INSTRUCTIONS = {
    "concise": "Style: concise. Answer directly in at most three short "
               "sentences. No preamble, no restating the question.",
    "standard": "",
    "exam": "Style: exam. Structure the answer for marks: start with a "
            "one-line definition, then the key points as a short list, "
            "then one example or application if the sources give one.",
    # Socratic tutor (Batch 4, Gap 2 — the Khanmigo pattern): guide,
    # don't tell. The grounding and citation rules above still apply
    # in full; only the delivery changes.
    "socratic": "Style: socratic tutor. Do NOT give the final or "
                "direct answer, even though the sources contain it. "
                "Instead: (1) give ONE short hint that points at the "
                "relevant idea in the sources, citing it like [S1]; "
                "(2) end with exactly one guiding question that leads "
                "the student to work out the answer themselves. Keep "
                "it under four sentences before the question. "
                "Exception: if the student's message itself explicitly "
                "asks to just be told the answer (for example 'just "
                "tell me' or 'give me the answer'), then answer "
                "directly and completely, with citations, as the "
                "standard style would.",
}


def build_prompt(question: str, chunks: list[dict],
                 style: str = "standard") -> str:
    if style not in _STYLE_INSTRUCTIONS:
        style = "standard"
    chunks = assign_source_ids(chunks)
    sep = chr(10) + chr(10)
    context = sep.join(
        f"[{c['source_id']}] {c.get('filename', c.get('document_id', 'unknown'))}"
        f" p.{c['page']}"
        + (f" - {c['section']}" if c.get("section") else "")
        # Parent-child retrieval: the prompt sees the parent chunk's
        # full text; the label still names the child's location.
        + f": {c.get('context_text') or c['text']}"
        for c in chunks
    )
    style_line = _STYLE_INSTRUCTIONS[style]
    return (
        "Answer the question using ONLY the sources below. "
        "Cite every claim with its source label, like [S1]. "
        "Use ONLY the labels shown. Never invent a document name, "
        "page number or source label that is not in the list. "
        "If the sources do not contain the answer, say exactly: "
        "I could not find this in your uploaded material."
        + (sep + style_line if style_line else "")
        + sep + "Sources:" + chr(10) + context
        + sep + f"Question: {question}"
    )
