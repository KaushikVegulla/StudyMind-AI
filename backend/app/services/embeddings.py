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
returned vectors stay complete and in input order. Hosted Gemini calls batch 20 texts per request by default
(``GEMINI_EMBED_BATCH_SIZE``, clamped to the API maximum of 100).
Gemini meters embedding quota per TEXT, not per HTTP call: the
free tier allows about 100 texts/minute and 30k input
tokens/minute, so one 100-text batch plus an 84-text batch inside
a minute is a 429, however few HTTP calls that is. Hosted calls
are therefore paced client-side (``GEMINI_EMBED_TEXTS_PER_MINUTE``
/ ``GEMINI_EMBED_TOKENS_PER_MINUTE``, defaults 90 / 24000) and a
429/413 batch is split and retried after the provider's retry
delay instead of failing the document. Failures are logged and
reported by safe category (quota/auth/timeout/...) — never with
document text or credentials.
"""
from __future__ import annotations

import gc
import logging
import math
import os
import re
import threading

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

# Texts per hosted Gemini batchEmbedContents request. The API
# accepts up to 100, but quota is metered per text (free tier
# ~100 texts/minute), so smaller batches plus pacing below keep
# a large document inside the window instead of 429ing on batch 2.
DEFAULT_GEMINI_EMBED_BATCH_SIZE = 20
MAX_GEMINI_EMBED_BATCH_SIZE = 100
DEFAULT_GEMINI_TEXTS_PER_MINUTE = 90
DEFAULT_GEMINI_TOKENS_PER_MINUTE = 24000
GEMINI_TIMEOUT_SECONDS = 30.0
# Longest single quota wait (provider retry delay is honoured up
# to this; background ingestion can afford a minute, a question
# cannot — query pacing waits are capped far lower in _pace).
MAX_QUOTA_WAIT_SECONDS = 75.0
QUERY_PACE_WAIT_SECONDS = 5.0

logger = logging.getLogger(__name__)


class EmbeddingError(RuntimeError):
    """Embeddings unavailable, with a safe failure category.

    ``category`` is one of quota / auth / model_unavailable /
    bad_request / payload_too_large / timeout / unavailable /
    malformed_response / not_configured. It is safe to show the
    owner and to log: it never carries document text, provider
    response bodies, or credentials."""

    def __init__(self, category: str, status: int | None = None):
        self.category = category
        self.status = status
        super().__init__(f"embeddings unavailable ({category})")


_CATEGORY_LABELS = {
    "quota": "the embedding provider's rate limit was reached",
    "auth": "the embedding provider rejected the configured key",
    "model_unavailable": "the configured embedding model is unavailable",
    "bad_request": "the embedding provider rejected the request",
    "payload_too_large": "the embedding request was too large",
    "timeout": "the embedding provider timed out",
    "unavailable": "the embedding provider was unreachable",
    "malformed_response": "the embedding provider returned an unreadable response",
    "not_configured": "no embeddings runtime is configured",
}


def failure_category(exc: BaseException) -> str:
    if isinstance(exc, EmbeddingError):
        return exc.category
    return "unavailable"


def failure_label(exc: BaseException) -> str:
    return _CATEGORY_LABELS.get(failure_category(exc),
                                _CATEGORY_LABELS["unavailable"])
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


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def gemini_batch_size() -> int:
    return min(MAX_GEMINI_EMBED_BATCH_SIZE,
               max(1, _env_int("GEMINI_EMBED_BATCH_SIZE",
                               DEFAULT_GEMINI_EMBED_BATCH_SIZE)))


def _sleep(seconds: float) -> None:
    # Shared indirection with llm.py so tests fake one clock.
    from . import llm
    llm._sleep(seconds)


def _now() -> float:
    from . import llm
    return llm._now()


# Sliding-window reservations (scheduled_time, texts, est_tokens)
# for hosted Gemini calls. Quota is per text/token, so every
# attempt — retries and split halves included — reserves its own
# slot before it is sent.
_pace_lock = threading.Lock()
_pace_events: list[tuple[float, int, int]] = []


def _reset_gemini_pace() -> None:
    """Test helper: forget pacing reservations."""
    with _pace_lock:
        _pace_events.clear()


def _estimate_tokens(texts: list[str]) -> int:
    return sum(max(1, (len(t) + 3) // 4) for t in texts)


def _pace_gemini(texts: list[str], *, query: bool) -> None:
    """Wait until this batch fits the per-minute text/token budget.

    Document ingestion waits as long as needed (it runs in the
    background); a question waits at most QUERY_PACE_WAIT_SECONDS
    and then degrades to keyword retrieval instead of hanging."""
    texts_limit = _env_int("GEMINI_EMBED_TEXTS_PER_MINUTE",
                           DEFAULT_GEMINI_TEXTS_PER_MINUTE)
    tokens_limit = _env_int("GEMINI_EMBED_TOKENS_PER_MINUTE",
                            DEFAULT_GEMINI_TOKENS_PER_MINUTE)
    if texts_limit <= 0 and tokens_limit <= 0:
        return
    tokens = _estimate_tokens(texts)
    with _pace_lock:
        now = _now()
        _pace_events[:] = [e for e in _pace_events
                           if e[0] > now - 60.0]
        candidate = now
        while True:
            window = [e for e in _pace_events
                      if candidate - 60.0 < e[0] <= candidate]
            used_texts = sum(e[1] for e in window)
            used_tokens = sum(e[2] for e in window)
            if ((texts_limit <= 0
                 or used_texts + len(texts) <= texts_limit)
                    and (tokens_limit <= 0
                         or used_tokens + tokens <= tokens_limit)):
                break
            # A single batch larger than the whole budget can
            # never fit; send it anyway once the window is empty
            # and let split-retry handle the provider's answer.
            if not window:
                break
            candidate = min(e[0] for e in window) + 60.0 + 0.01
        wait = candidate - now
        if query and wait > QUERY_PACE_WAIT_SECONDS:
            raise EmbeddingError("quota")
        _pace_events.append((candidate, len(texts), tokens))
    if wait > 0:
        logger.info(
            "Pacing Gemini embedding batch: texts=%s est_tokens=%s "
            "wait=%.1fs", len(texts), tokens, wait)
        _sleep(wait)


def _google_error_info(resp) -> dict:
    """Safe fields from a Google error body: status name, quota
    ids, retry delay. Never the message (it can echo input)."""
    info: dict = {}
    try:
        error = (resp.json() or {}).get("error") or {}
    except Exception:
        return info
    if isinstance(error.get("status"), str):
        info["status_name"] = error["status"][:64]
    message = str(error.get("message") or "")
    if "api key" in message.lower():
        info["api_key_rejected"] = True
    quota_ids = []
    for detail in error.get("details") or []:
        if not isinstance(detail, dict):
            continue
        delay = detail.get("retryDelay")
        if isinstance(delay, str):
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", delay)
            if match:
                info["retry_delay"] = float(match.group(1))
        for violation in detail.get("violations") or []:
            if isinstance(violation, dict):
                for key in ("quotaId", "quota_id", "quotaMetric",
                            "quota_metric"):
                    value = violation.get(key)
                    if isinstance(value, str) and re.fullmatch(
                            r"[A-Za-z0-9_./-]{1,160}", value):
                        quota_ids.append(value)
    if quota_ids:
        info["quota_ids"] = quota_ids[:4]
    return info


def _retry_after_seconds(resp, info: dict) -> float | None:
    header = None
    try:
        header = resp.headers.get("Retry-After")
    except Exception:
        pass
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass
    return info.get("retry_delay")


def _classify_http(status: int, info: dict) -> str:
    if status == 429:
        return "quota"
    if status == 413:
        return "payload_too_large"
    if status in (401, 403) or info.get("api_key_rejected") or \
            info.get("status_name") in ("UNAUTHENTICATED",
                                        "PERMISSION_DENIED"):
        return "auth"
    if status == 404:
        return "model_unavailable"
    if status == 400:
        return "bad_request"
    return "unavailable"


def _gemini_model() -> str:
    model = (os.getenv("GEMINI_EMBEDDING_MODEL")
             or DEFAULT_GEMINI_EMBEDDING_MODEL).strip()
    return model.removeprefix("models/")


def _encode_gemini_batch(texts: list[str], task_type: str,
                         *, query: bool) -> list[list[float]]:
    """One batchEmbedContents call, with split-and-wait recovery.

    A 429/413 on a multi-text batch splits it in half (after the
    provider's retry delay on 429) instead of failing the whole
    document; a single-text 429 waits out the quota window a few
    times. 5xx/timeout/transport retry with short backoff. Every
    attempt is paced and logged by category/status only."""
    from . import llm
    import httpx

    model = _gemini_model()
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:batchEmbedContents")
    chars = sum(len(t) for t in texts)
    transient_attempts = 0
    quota_waits = 0
    while True:
        _pace_gemini(texts, query=query)
        try:
            resp = llm._post(
                url,
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                payload={"requests": [
                    {"model": f"models/{model}",
                     "content": {"parts": [{"text": text}]},
                     "taskType": task_type,
                     "outputDimensionality": EMBEDDING_DIM}
                    for text in texts]},
                timeout=GEMINI_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response else 0
            info = _google_error_info(exc.response) if exc.response else {}
            category = _classify_http(status, info)
            retry_delay = (_retry_after_seconds(exc.response, info)
                           if exc.response else None)
            logger.warning(
                "Gemini embedding failed category=%s status=%s "
                "batch_texts=%s batch_chars=%s quota=%s",
                category, status, len(texts), chars,
                ",".join(info.get("quota_ids") or []) or "-")
            llm._record_failure("gemini")
            if status in (429, 413) and len(texts) > 1:
                if status == 429 and retry_delay:
                    _sleep(min(retry_delay, MAX_QUOTA_WAIT_SECONDS))
                mid = len(texts) // 2
                logger.info(
                    "Splitting Gemini embedding batch %s -> %s + %s "
                    "after HTTP %s", len(texts), mid,
                    len(texts) - mid, status)
                return (_encode_gemini_batch(texts[:mid], task_type,
                                             query=query)
                        + _encode_gemini_batch(texts[mid:], task_type,
                                               query=query))
            if status == 429 and quota_waits < 3 and not query:
                quota_waits += 1
                wait = min(retry_delay or 60.0, MAX_QUOTA_WAIT_SECONDS)
                logger.info(
                    "Waiting %.1fs for Gemini embedding quota "
                    "(wait %s/3)", wait, quota_waits)
                _sleep(wait)
                continue
            if status >= 500 and transient_attempts < 2:
                transient_attempts += 1
                _sleep(0.5 * (2 ** (transient_attempts - 1)))
                continue
            raise EmbeddingError(category, status) from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            category = ("timeout" if isinstance(exc, httpx.TimeoutException)
                        else "unavailable")
            logger.warning(
                "Gemini embedding failed category=%s batch_texts=%s "
                "batch_chars=%s error=%s", category, len(texts), chars,
                type(exc).__name__)
            llm._record_failure("gemini")
            if transient_attempts < 2:
                transient_attempts += 1
                _sleep(0.5 * (2 ** (transient_attempts - 1)))
                continue
            raise EmbeddingError(category) from exc
        break
    llm._record_success("gemini")
    try:
        embeddings = resp.json().get("embeddings") or []
    except Exception as exc:
        logger.warning("Gemini embedding malformed response "
                       "batch_texts=%s", len(texts))
        raise EmbeddingError("malformed_response") from exc
    if len(embeddings) != len(texts):
        logger.warning(
            "Gemini embedding count mismatch got=%s want=%s",
            len(embeddings), len(texts))
        raise EmbeddingError("malformed_response")
    vectors: list[list[float]] = []
    for embedding in embeddings:
        values = [float(v) for v in embedding.get("values") or []]
        if len(values) != EMBEDDING_DIM:
            raise EmbeddingError("malformed_response")
        # Below the full 3072 dimensions Gemini does not
        # pre-normalise; cosine search assumes unit vectors.
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0:
            raise EmbeddingError("malformed_response")
        vectors.append([v / norm for v in values])
    return vectors


def _encode_gemini(texts: list[str], task_type: str,
                   *, query: bool = False) -> list[list[float]]:
    batch_size = gemini_batch_size()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        vectors.extend(_encode_gemini_batch(
            texts[start:start + batch_size], task_type, query=query))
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
                    "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                    query=query)
            local_texts = ([QUERY_PREFIX + t for t in texts]
                           if query else texts)
            return _encode_local(name, local_texts)
        except Exception as exc:  # hosted failure / model load failure
            if name != "gemini":
                # A local model that failed to load will fail again;
                # a hosted failure may be a transient 429/503, so
                # Gemini is retried on the next call.
                _load_failed.add(name)
            errors.append(exc)
            logger.warning(
                "Embedding backend %s failed category=%s query=%s "
                "texts=%s", name, failure_category(exc), query,
                len(texts))
    for exc in errors:
        if isinstance(exc, EmbeddingError):
            raise exc
    if errors:
        raise EmbeddingError("unavailable") from errors[-1]
    raise EmbeddingError("not_configured")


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
