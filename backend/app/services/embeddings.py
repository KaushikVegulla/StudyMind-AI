"""Embeddings interface.

Model: BAAI/bge-small-en-v1.5, 384 dimensions, run locally with no
API key. It replaced all-MiniLM-L6-v2, which truncates beyond 256
word pieces and scores far lower on retrieval benchmarks (MTEB
retrieval about 41.9 vs 51.7). Same 384 dimensions, so stored
pgvector columns need no migration, but chunks embedded by another
model must be re-embedded after an upload or re-ingest because the
vector space changed.

Two local runtimes can serve the model, tried in this order:

1. **fastembed** — ONNX runtime build. Small install, no torch, so it
   is the one that fits a free-tier web service (512 MB RAM class).
2. **sentence-transformers** — the original runtime; heavier (torch),
   kept for machines that already have it.

If neither is importable, embeddings are unavailable and retrieval
falls back to keyword mode; the active embedder is always reported
honestly (see ``active_embedder_name`` and the /health endpoint),
never hidden. ``EMBEDDINGS_BACKEND`` can force one backend
(``fastembed`` / ``sentence-transformers``) or disable embeddings
(``none``) — CI uses ``none`` so tests never download a model.

bge models expect an instruction prefix on the QUERY side only:
``Represent this sentence for searching relevant passages: ``.
Passages are embedded without it. The prefix is applied by
``embed_query`` for both runtimes, so behaviour is identical no
matter which one is installed. Use ``embed_query`` for questions and
``embed_texts`` for document chunks.

Models load lazily on first use, so the API runs fine before the
optional dependency is installed; a backend whose model fails to
load is marked failed for the rest of the process and the next
backend in the chain is tried instead.

Encoding is memory-bounded: texts are passed to the model in
batches of ``EMBED_BATCH_SIZE`` (default 16, env-tunable, clamped
to at most 32 so configuration cannot re-create an unbounded
batch) instead of one call for the whole ingest. A single
unbounded ONNX batch for a large document (169 chunks from one
web page) spiked a 512 MB free-tier instance past its memory
limit and crashed it
(2026-12-04, Gap 1.2); batching keeps the peak at one batch's
activations while the returned vectors stay complete and in
input order.
"""
from __future__ import annotations

import os

MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# Texts per model call inside embed_texts. Small enough that one
# batch's ONNX activations fit comfortably in a 512 MB instance,
# large enough that per-call overhead stays negligible. The env
# override is clamped to MAX_EMBED_BATCH_SIZE: batching is a
# memory bound, not just a tuning knob.
DEFAULT_EMBED_BATCH_SIZE = 16
MAX_EMBED_BATCH_SIZE = 32

_BACKENDS = ("fastembed", "sentence-transformers")

_models: dict[str, object] = {}
_load_failed: set[str] = set()


def _forced_backend() -> str | None:
    value = (os.getenv("EMBEDDINGS_BACKEND") or "").strip().lower()
    return value or None


def _importable(module: str) -> bool:
    try:
        __import__(module)
        return True
    except ImportError:
        return False


def _backend_available(name: str) -> bool:
    forced = _forced_backend()
    if forced == "none":
        return False
    if forced is not None and forced != name:
        return False
    if name in _load_failed:
        return False
    module = "fastembed" if name == "fastembed" else "sentence_transformers"
    return _importable(module)


def active_embedder_name() -> str | None:
    """Name of the runtime that will serve embeddings, or None.

    One of ``"fastembed"``, ``"sentence-transformers"`` or None when
    no runtime is installed (keyword-only retrieval)."""
    for name in _BACKENDS:
        if _backend_available(name):
            return name
    return None


def embeddings_available() -> bool:
    return active_embedder_name() is not None


def _load_model(name: str):
    if name in _models:
        return _models[name]
    if name == "fastembed":
        from fastembed import TextEmbedding

        model = TextEmbedding(model_name=MODEL_NAME)
    else:
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(MODEL_NAME)
    _models[name] = model
    return model


def _embed_batch_size() -> int:
    try:
        size = int(os.getenv("EMBED_BATCH_SIZE")
                   or DEFAULT_EMBED_BATCH_SIZE)
    except ValueError:
        return DEFAULT_EMBED_BATCH_SIZE
    return min(MAX_EMBED_BATCH_SIZE, max(1, size))


def _encode_with(name: str, texts: list[str]) -> list[list[float]]:
    model = _load_model(name)
    batch_size = _embed_batch_size()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        if name == "fastembed":
            encoded = model.embed(batch)
        else:
            encoded = model.encode(batch, normalize_embeddings=True)
        # Materialise this batch before the next call so its
        # activations/generator can be freed; only the plain float
        # vectors (384 per text) are kept. If a batch raises, the
        # exception propagates and embed_texts falls through to the
        # next backend from scratch — partial results are never
        # returned.
        vectors.extend(list(map(float, v)) for v in encoded)
    return vectors


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed passages. Raises RuntimeError when no runtime can serve
    (not installed, or every installed runtime failed to load) so
    callers can fall back to keyword retrieval."""
    errors = []
    for name in _BACKENDS:
        if not _backend_available(name):
            continue
        try:
            return _encode_with(name, texts)
        except Exception as exc:  # model download / load failure
            _load_failed.add(name)
            errors.append(f"{name}: {exc}")
    detail = "; ".join(errors) if errors else "no embeddings runtime installed"
    raise RuntimeError(
        f"Embeddings unavailable ({detail}). Install fastembed "
        "(see backend/requirements.txt) to enable vector embeddings.")


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]


def embed_query(text: str) -> list[float]:
    """Embed a search question with the bge query instruction prefix."""
    return embed_texts([QUERY_PREFIX + text])[0]
