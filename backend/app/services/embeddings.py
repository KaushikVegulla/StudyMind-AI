"""Embeddings interface.

Backends when ``EMBEDDINGS_BACKEND`` is unset (auto): hosted
Gemini when ``GEMINI_API_KEY`` is configured, otherwise the local
bge-small runtimes.

1. **gemini** — ``gemini-embedding-001`` (env
   ``GEMINI_EMBEDDING_MODEL``) over the same plain-HTTPS path as
   services/llm.py, keyed by ``GEMINI_API_KEY``. This is the
   primary on the deployed free tier: embedding a large document
   with a local ONNX model spiked a 512 MB instance past its memory
   limit and the process was killed mid-upload, while a hosted
   batch call costs no local model memory at all. Requests ask for
   ``outputDimensionality`` 384 so stored pgvector columns need no
   migration, and vectors are L2-normalised here because Gemini
   only pre-normalises its full 3072-dimension output. Document
   chunks use task type ``RETRIEVAL_DOCUMENT`` and questions
   ``RETRIEVAL_QUERY`` (see ``embed_query``).
2. **fastembed** — ONNX runtime build of BAAI/bge-small-en-v1.5,
   384 dimensions, no API key. Small install, no torch.
3. **sentence-transformers** — the original bge runtime; heavier
   (torch), kept for machines that already have it.

Vector-space warning: Gemini vectors and bge vectors live in
different spaces even at the same 384 dimensions. Documents
embedded by one must be re-embedded (re-uploaded) after switching
to the other, or vector search compares across spaces and only
keyword retrieval stays meaningful. The same applied to the
earlier all-MiniLM -> bge change.

``EMBEDDINGS_BACKEND`` forces one backend (``gemini`` /
``fastembed`` / ``sentence-transformers``) or disables embeddings
(``none`` — CI uses it so tests never call a hosted API or download
a model). When a Gemini key is configured (auto or forced), a
Gemini failure never falls through to a local runtime: that would
mix vector spaces and, on the deployed free tier, load the ONNX
model whose memory spike this design exists to avoid. The call
raises RuntimeError instead and retrieval degrades cleanly to
keyword mode. Local runtimes are tried in order only when no
Gemini key is configured (or one is forced). The active embedder
is always reported honestly (see ``active_embedder_name`` and the
/health endpoint), never hidden.

bge models expect an instruction prefix on the QUERY side only:
``Represent this sentence for searching relevant passages: ``.
Passages are embedded without it, and the prefix is never sent to
Gemini (its task types carry that signal instead). Use
``embed_query`` for questions and ``embed_texts`` for chunks.

Local models load lazily on first use, so the API runs fine before
the optional dependency is installed; a local backend whose model
fails to load is marked failed for the rest of the process and the
next local backend is tried instead. Gemini calls retry transient
failures (429/5xx/timeout/transport) with the same backoff helper
as LLM calls, and a Gemini failure is not marked permanent — the
next call tries Gemini again.

Local encoding is memory-bounded: texts are passed to the model in
batches of ``EMBED_BATCH_SIZE`` (default 8, env-tunable, clamped
to at most 8 so configuration cannot re-create an unbounded
batch) with a single ONNX thread, instead of one call for the
whole ingest. A single unbounded ONNX batch for a large document
(169 chunks from one web page) spiked a 512 MB free-tier instance
past its memory limit and crashed it (2026-12-04, Gap 1.2), and
batches of 16 with uncapped threads still OOM-killed it on a
~130-chunk document (2026-12-29); batching at 8 with threads=1
keeps the peak at one small batch's activations while the
returned vectors stay complete and in input order. Hosted Gemini
calls batch up to 100 texts per request — no local activations,
so the bound there is request size, not memory.
"""
from __future__ import annotations

import gc
import math
import os

MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# Texts per local model call inside embed_texts. Small enough that
# one batch's ONNX activations fit comfortably in a 512 MB
# instance, large enough that per-call overhead stays negligible.
# The env override is clamped to MAX_EMBED_BATCH_SIZE: batching is
# a memory bound, not just a tuning knob.
DEFAULT_EMBED_BATCH_SIZE = 8
MAX_EMBED_BATCH_SIZE = 8

# Texts per hosted Gemini batchEmbedContents request.
GEMINI_EMBED_BATCH_SIZE = 100
GEMINI_TIMEOUT_SECONDS = 30.0
DEFAULT_GEMINI_EMBEDDING_MODEL = "gemini-embedding-001"

_BACKENDS = ("gemini", "fastembed", "sentence-transformers")

_models: dict[str, object] = {}
_load_failed: set[str] = set()


def _forced_backend() -> str | None:
    value = (os.getenv("EMBEDDINGS_BACKEND") or "").strip().lower()
    if value in ("", "auto"):
        return None
    return value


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
    if name == "gemini":
        return bool(os.getenv("GEMINI_API_KEY"))
    module = "fastembed" if name == "fastembed" else "sentence_transformers"
    return _importable(module)


def active_embedder_name() -> str | None:
    """Name of the runtime that will serve embeddings, or None.

    One of ``"gemini"``, ``"fastembed"``,
    ``"sentence-transformers"`` or None when nothing can serve
    (keyword-only retrieval). When a Gemini key is configured this
    is ``"gemini"`` even while Gemini is failing: the failure
    degrades that call to keyword retrieval, it does not silently
    switch vector spaces."""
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

        try:
            # One ONNX thread: uncapped threading multiplies the
            # activation arenas on a small instance. Older/newer
            # fastembed builds without the kwarg fall back plainly.
            model = TextEmbedding(model_name=MODEL_NAME, threads=1)
        except TypeError:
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


def _encode_local(name: str, texts: list[str]) -> list[list[float]]:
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
        # exception propagates and the caller falls through to the
        # next backend from scratch — partial results are never
        # returned.
        vectors.extend(list(map(float, v)) for v in encoded)
        gc.collect()
    return vectors


def _gemini_model() -> str:
    model = (os.getenv("GEMINI_EMBEDDING_MODEL")
             or DEFAULT_GEMINI_EMBEDDING_MODEL).strip()
    return model.removeprefix("models/")


def _encode_gemini(texts: list[str], task_type: str) -> list[list[float]]:
    # Reuse llm.py's POST helper so proxy/TLS handling matches every
    # other Gemini call this backend makes. Imported here, not at
    # module top, to keep the import graph one-directional
    # (llm.generate_answer reaches rag, which imports this module).
    from . import llm

    model = _gemini_model()
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:batchEmbedContents")
    vectors: list[list[float]] = []
    for start in range(0, len(texts), GEMINI_EMBED_BATCH_SIZE):
        batch = texts[start:start + GEMINI_EMBED_BATCH_SIZE]

        def _request_batch(batch=batch):
            resp = llm._post(
                url,
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                payload={"requests": [
                    {"model": f"models/{model}",
                     "content": {"parts": [{"text": text}]},
                     "taskType": task_type,
                     "outputDimensionality": EMBEDDING_DIM}
                    for text in batch]},
                timeout=GEMINI_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            return resp

        # Same retry/backoff discipline as LLM calls: 429/5xx,
        # timeouts and transport errors get up to LLM_MAX_ATTEMPTS
        # attempts (default 3); a malformed 200 body is not
        # retryable and raises below.
        resp = llm._call_with_retry("gemini", _request_batch)
        embeddings = resp.json().get("embeddings") or []
        if len(embeddings) != len(batch):
            raise ValueError(
                f"Gemini returned {len(embeddings)} embeddings for "
                f"{len(batch)} texts")
        for embedding in embeddings:
            values = [float(v) for v in embedding.get("values") or []]
            if len(values) != EMBEDDING_DIM:
                raise ValueError(
                    f"Gemini returned a {len(values)}-dimension "
                    f"embedding, expected {EMBEDDING_DIM}")
            # Below the full 3072 dimensions Gemini does not
            # pre-normalise; cosine search assumes unit vectors.
            norm = math.sqrt(sum(v * v for v in values))
            if norm == 0:
                raise ValueError("Gemini returned a zero embedding")
            vectors.append([v / norm for v in values])
    return vectors


def _embed(texts: list[str], *, query: bool) -> list[list[float]]:
    """Embed through the backend chain. ``query`` selects the
    query-side treatment per backend: Gemini task type
    RETRIEVAL_QUERY with no bge prefix, local bge with the prefix.
    Raises RuntimeError when no runtime can serve so callers can
    fall back to keyword retrieval."""
    # A configured Gemini key pins the vector space: never fall
    # through to a local runtime on Gemini failure (mixed spaces,
    # and the ONNX load is the free-tier OOM this avoids). Local
    # chain only when no key is configured or a local backend is
    # forced (_backend_available filters forced/none).
    if _forced_backend() is None and os.getenv("GEMINI_API_KEY"):
        chain = ("gemini",)
    else:
        chain = _BACKENDS
    errors = []
    for name in chain:
        if not _backend_available(name):
            continue
        try:
            if name == "gemini":
                return _encode_gemini(
                    texts,
                    "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT")
            local_texts = ([QUERY_PREFIX + t for t in texts]
                           if query else texts)
            return _encode_local(name, local_texts)
        except Exception as exc:  # hosted failure / model load failure
            if name != "gemini":
                # A local model that failed to load will fail again;
                # a hosted failure may be a transient 429/503, so
                # Gemini is retried on the next call.
                _load_failed.add(name)
            errors.append(f"{name}: {exc}")
    detail = "; ".join(errors) if errors else "no embeddings runtime installed"
    raise RuntimeError(
        f"Embeddings unavailable ({detail}). Configure GEMINI_API_KEY "
        "for hosted embeddings or install fastembed (see "
        "backend/requirements.txt) for local embeddings.")


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed document passages. Raises RuntimeError when no runtime
    can serve (not configured/installed, or every available runtime
    failed) so callers can fall back to keyword retrieval."""
    return _embed(texts, query=False)


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]


def embed_query(text: str) -> list[float]:
    """Embed a search question: RETRIEVAL_QUERY task type on Gemini,
    the bge instruction prefix on the local runtimes."""
    return _embed([text], query=True)[0]
