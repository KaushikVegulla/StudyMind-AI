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
- Gemini failure falls through to fastembed in auto mode, and a
  forced Gemini backend raises instead of falling through.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import math
import types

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
    yield posts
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


def test_gemini_batches_at_one_hundred(gemini_env):
    posts = gemini_env
    vectors = embeddings.embed_texts([f"chunk {i}" for i in range(250)])
    assert len(vectors) == 250
    assert [len(p["payload"]["requests"]) for p in posts] == \
        [100, 100, 50]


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


def test_gemini_failure_falls_through_to_fastembed(
        gemini_env, monkeypatch):
    def failing_post(url, headers, payload, timeout=None):
        raise RuntimeError("hosted embeddings down")

    monkeypatch.setattr(llm, "_post", failing_post)
    vectors = embeddings.embed_texts(["hello notes"])
    assert vectors[0][0] == 0.1  # served by fastembed
    assert _FakeFastEmbed.calls
    # Gemini is not marked permanently failed: it stays primary
    # for the next call (hosted failures are transient).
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


def test_gemini_bad_response_shape_falls_through(
        gemini_env, monkeypatch):
    monkeypatch.setattr(
        llm, "_post",
        lambda url, headers, payload, timeout=None:
        _FakeResponse({"embeddings": [{"values": [0.1, 0.2]}]}))
    vectors = embeddings.embed_texts(["hello notes"])
    assert vectors[0][0] == 0.1  # wrong dimension: fastembed served
