"""Hosted Gemini embeddings: the primary backend.

Local fastembed OOM-killed the 512 MB free-tier instance embedding
a large document; hosted ``gemini-embedding-001`` batch calls cost
no local model memory. These tests mock the HTTP POST (the same
``llm._post`` helper every Gemini call uses) and pin:

- auto chain: Gemini first when GEMINI_API_KEY is set, local
  runtimes otherwise; EMBEDDINGS_BACKEND forces one backend;
- the batchEmbedContents request shape (model, task type,
  outputDimensionality 384, x-goog-api-key header) and batching;
- L2 normalisation of the truncated-dimension vectors;
- RETRIEVAL_QUERY for questions with no bge prefix, while local
  backends still get the prefix;
- with a Gemini key configured (auto or forced) a Gemini failure
  raises RuntimeError and never falls through to a local runtime
  (mixed vector spaces + the free-tier ONNX OOM);
- transient Gemini failures (429/5xx/timeout/transport) retry with
  backoff, non-retryable ones do not.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import math
import types

import httpx
import pytest

from app.services import embeddings, llm


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeFastEmbed:
    calls = []
    init_kwargs = []

    def __init__(self, model_name=None, threads=None):
        type(self).init_kwargs.append(
            {"model_name": model_name, "threads": threads})

    def embed(self, texts):
        type(self).calls.append(list(texts))
        return [[0.1] * embeddings.EMBEDDING_DIM for _ in texts]


@pytest.fixture
def gemini_env(monkeypatch):
    embeddings._models.clear()
    embeddings._load_failed.clear()
    _FakeFastEmbed.calls = []
    _FakeFastEmbed.init_kwargs = []
    fe = types.ModuleType("fastembed")
    fe.TextEmbedding = _FakeFastEmbed
    monkeypatch.setitem(sys.modules, "fastembed", fe)
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    monkeypatch.delenv("EMBEDDINGS_BACKEND", raising=False)
    monkeypatch.delenv("GEMINI_EMBEDDING_MODEL", raising=False)
    for var in ("GEMINI_EMBED_BATCH_SIZE",
                "GEMINI_EMBED_TEXTS_PER_MINUTE",
                "GEMINI_EMBED_TOKENS_PER_MINUTE"):
        monkeypatch.delenv(var, raising=False)
    embeddings._reset_gemini_pace()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    posts = []

    def fake_post(url, headers, payload, timeout=None):
        posts.append({"url": url, "headers": headers,
                      "payload": payload, "timeout": timeout})
        # Deliberately unnormalised: [3, 4, 0, ...] has norm 5.
        return _FakeResponse({"embeddings": [
            {"values": [3.0, 4.0] + [0.0] * 382}
            for _ in payload["requests"]]})

    monkeypatch.setattr(llm, "_post", fake_post)
    # Retry backoff must not actually sleep in tests, and provider
    # failure/cooldown state must not leak between tests.
    llm._reset_provider_state()
    monkeypatch.setattr(llm, "_sleep", lambda seconds: None)
    monkeypatch.setattr(llm, "_jitter", lambda delay: 0.0)
    yield posts
    embeddings._reset_gemini_pace()
    llm._reset_provider_state()
    embeddings._models.clear()
    embeddings._load_failed.clear()


def test_gemini_is_primary_when_key_is_set(gemini_env):
    assert embeddings.active_embedder_name() == "gemini"
    assert embeddings.embeddings_available() is True
    vectors = embeddings.embed_texts(["hello notes"])
    assert len(vectors[0]) == 384
    assert _FakeFastEmbed.calls == []


def test_gemini_request_shape_and_normalisation(gemini_env):
    posts = gemini_env
    vectors = embeddings.embed_texts(["alpha", "beta"])
    assert len(posts) == 1
    post = posts[0]
    assert post["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-embedding-001:batchEmbedContents")
    assert post["headers"] == {"x-goog-api-key": "test-key-not-real"}
    assert post["timeout"] == embeddings.GEMINI_TIMEOUT_SECONDS
    requests = post["payload"]["requests"]
    assert [r["content"]["parts"][0]["text"] for r in requests] == \
        ["alpha", "beta"]
    for request in requests:
        assert request["model"] == "models/gemini-embedding-001"
        assert request["taskType"] == "RETRIEVAL_DOCUMENT"
        assert request["outputDimensionality"] == 384
    # [3, 4, 0...] normalised to unit length.
    assert vectors[0][0] == pytest.approx(0.6)
    assert vectors[0][1] == pytest.approx(0.8)
    assert math.sqrt(sum(v * v for v in vectors[0])) == \
        pytest.approx(1.0)


def test_gemini_batches_at_twenty_by_default(gemini_env):
    # Quota is metered per text (free tier ~100/minute): 100-text
    # batches exhaust the window in two calls and 429.
    posts = gemini_env
    vectors = embeddings.embed_texts([f"chunk {i}" for i in range(250)])
    assert len(vectors) == 250
    assert [len(p["payload"]["requests"]) for p in posts] == \
        [20] * 12 + [10]


def test_gemini_batch_size_env_tunable_and_clamped(gemini_env, monkeypatch):
    monkeypatch.setenv("GEMINI_EMBED_BATCH_SIZE", "500")
    assert embeddings.gemini_batch_size() == 100
    monkeypatch.setenv("GEMINI_EMBED_BATCH_SIZE", "7")
    assert embeddings.gemini_batch_size() == 7
    monkeypatch.setenv("GEMINI_EMBED_BATCH_SIZE", "junk")
    assert embeddings.gemini_batch_size() == 20


def test_gemini_query_uses_retrieval_query_without_bge_prefix(gemini_env):
    posts = gemini_env
    embeddings.embed_query("what is a stack?")
    request = posts[0]["payload"]["requests"][0]
    assert request["taskType"] == "RETRIEVAL_QUERY"
    assert request["content"]["parts"][0]["text"] == "what is a stack?"


def test_gemini_model_env_override(gemini_env, monkeypatch):
    posts = gemini_env
    monkeypatch.setenv("GEMINI_EMBEDDING_MODEL", "custom-embed-2")
    embeddings.embed_texts(["hello"])
    assert "/models/custom-embed-2:batchEmbedContents" in posts[0]["url"]
    assert posts[0]["payload"]["requests"][0]["model"] == \
        "models/custom-embed-2"


def test_no_key_means_local_chain(gemini_env, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    assert embeddings.active_embedder_name() == "fastembed"
    embeddings.embed_query("what is a stack?")
    # Local bge still gets its instruction prefix, single thread.
    assert _FakeFastEmbed.calls[0][0] == \
        embeddings.QUERY_PREFIX + "what is a stack?"
    assert _FakeFastEmbed.init_kwargs[0]["threads"] == 1


def _status_error(status, payload=None, headers=None):
    request = httpx.Request("POST", "https://example.invalid")
    return httpx.HTTPStatusError(
        f"HTTP {status}",
        response=httpx.Response(status, request=request,
                                json=payload or {}, headers=headers),
        request=request)


def test_gemini_failure_never_falls_through_in_auto_mode(
        gemini_env, monkeypatch):
    def failing_post(url, headers, payload, timeout=None):
        raise RuntimeError("hosted embeddings down")

    monkeypatch.setattr(llm, "_post", failing_post)
    with pytest.raises(RuntimeError):
        embeddings.embed_texts(["hello notes"])
    # No local model was even constructed: no mixed vector space,
    # no ONNX load on the deployed instance.
    assert _FakeFastEmbed.calls == []
    assert _FakeFastEmbed.init_kwargs == []
    # Gemini stays primary for the next call (transient failure).
    assert embeddings.active_embedder_name() == "gemini"


def test_forced_gemini_never_falls_through(gemini_env, monkeypatch):
    monkeypatch.setenv("EMBEDDINGS_BACKEND", "gemini")

    def failing_post(url, headers, payload, timeout=None):
        raise RuntimeError("hosted embeddings down")

    monkeypatch.setattr(llm, "_post", failing_post)
    with pytest.raises(RuntimeError):
        embeddings.embed_texts(["hello notes"])
    assert _FakeFastEmbed.calls == []


def test_forced_fastembed_skips_gemini(gemini_env, monkeypatch):
    posts = gemini_env
    monkeypatch.setenv("EMBEDDINGS_BACKEND", "fastembed")
    assert embeddings.active_embedder_name() == "fastembed"
    embeddings.embed_texts(["hello notes"])
    assert posts == []
    assert _FakeFastEmbed.calls


def test_gemini_bad_response_shape_raises_without_fallthrough(
        gemini_env, monkeypatch):
    monkeypatch.setattr(
        llm, "_post",
        lambda url, headers, payload, timeout=None:
        _FakeResponse({"embeddings": [{"values": [0.1, 0.2]}]}))
    with pytest.raises(RuntimeError):
        embeddings.embed_texts(["hello notes"])
    assert _FakeFastEmbed.calls == []


def test_gemini_retries_429_then_succeeds(gemini_env, monkeypatch):
    calls = {"n": 0}
    real_post = llm._post

    def flaky_post(url, headers, payload, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _status_error(429)
        return real_post(url, headers, payload, timeout=timeout)

    monkeypatch.setattr(llm, "_post", flaky_post)
    vectors = embeddings.embed_texts(["hello notes"])
    assert calls["n"] == 3
    assert len(vectors[0]) == 384
    assert _FakeFastEmbed.calls == []


def test_gemini_retries_timeout_and_5xx_then_raises(
        gemini_env, monkeypatch):
    for make_error in (lambda: httpx.ReadTimeout("slow"),
                       lambda: _status_error(503),
                       lambda: httpx.ConnectError("no network")):
        calls = {"n": 0}

        def failing_post(url, headers, payload, timeout=None):
            calls["n"] += 1
            raise make_error()

        monkeypatch.setattr(llm, "_post", failing_post)
        with pytest.raises(RuntimeError):
            embeddings.embed_texts(["hello notes"])
        assert calls["n"] == 3  # LLM_MAX_ATTEMPTS default
        assert _FakeFastEmbed.calls == []


def test_gemini_non_retryable_error_is_not_retried(
        gemini_env, monkeypatch):
    calls = {"n": 0}

    def bad_request(url, headers, payload, timeout=None):
        calls["n"] += 1
        raise _status_error(400)

    monkeypatch.setattr(llm, "_post", bad_request)
    with pytest.raises(RuntimeError):
        embeddings.embed_texts(["hello notes"])
    assert calls["n"] == 1


def test_gemini_429_splits_batch_and_succeeds(gemini_env, monkeypatch):
    posts = gemini_env
    real_post = llm._post
    sizes = []

    def quota_post(url, headers, payload, timeout=None):
        sizes.append(len(payload["requests"]))
        if len(payload["requests"]) > 5:
            raise _status_error(429, {"error": {
                "status": "RESOURCE_EXHAUSTED",
                "message": "quota for secret chunk text",
                "details": [{"retryDelay": "1s", "violations": [
                    {"quotaId": "EmbedContentRequestsPerMinute"}]}]}})
        return real_post(url, headers, payload, timeout=timeout)

    monkeypatch.setattr(llm, "_post", quota_post)
    vectors = embeddings.embed_texts([f"chunk {i}" for i in range(20)])
    assert len(vectors) == 20
    assert sizes[0] == 20
    assert max(sizes[1:]) <= 10
    assert _FakeFastEmbed.calls == []


def test_gemini_quota_exhausted_category_and_log_safety(
        gemini_env, monkeypatch, caplog):
    def quota_post(url, headers, payload, timeout=None):
        raise _status_error(429, {"error": {
            "status": "RESOURCE_EXHAUSTED",
            "message": "quota exceeded for private notes text",
            "details": [{"retryDelay": "2s"}]}})

    monkeypatch.setattr(llm, "_post", quota_post)
    with caplog.at_level("WARNING", logger="app.services.embeddings"):
        with pytest.raises(embeddings.EmbeddingError) as caught:
            embeddings.embed_texts(["private notes text"])
    assert caught.value.category == "quota"
    assert caught.value.status == 429
    assert "rate limit" in embeddings.failure_label(caught.value)
    assert "category=quota" in caplog.text
    assert "private notes" not in caplog.text
    assert "test-key-not-real" not in caplog.text


def test_gemini_auth_failure_category(gemini_env, monkeypatch):
    monkeypatch.setattr(
        llm, "_post",
        lambda url, headers, payload, timeout=None: (_ for _ in ()).throw(
            _status_error(400, {"error": {
                "status": "INVALID_ARGUMENT",
                "message": "API key not valid"}})))
    with pytest.raises(embeddings.EmbeddingError) as caught:
        embeddings.embed_texts(["hello"])
    assert caught.value.category == "auth"


def test_gemini_pacing_respects_text_budget(gemini_env, monkeypatch):
    monkeypatch.setenv("GEMINI_EMBED_BATCH_SIZE", "10")
    monkeypatch.setenv("GEMINI_EMBED_TEXTS_PER_MINUTE", "10")
    monkeypatch.setenv("GEMINI_EMBED_TOKENS_PER_MINUTE", "0")
    sleeps = []
    monkeypatch.setattr(llm, "_sleep", sleeps.append)
    embeddings._reset_gemini_pace()
    embeddings.embed_texts([f"chunk {i}" for i in range(20)])
    # First 10 fit the minute budget; the next batch of 10 waits
    # for the window (fake sleep records it, no real delay).
    assert sleeps and max(sleeps) > 50
