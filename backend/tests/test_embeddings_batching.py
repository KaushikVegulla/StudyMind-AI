"""Gap 1.2: embed_texts must be memory-bounded.

A single unbounded model call for a whole ingest (169 chunks from
one web page) crashed the 512 MB production instance. These tests
use recording fakes (same pattern as test_batch3's fake runtimes)
to prove encoding happens in bounded batches, that results stay
complete and in input order, and that failure behaviour is
unchanged: a mid-encode failure falls through to the next backend
from scratch, and if no backend can serve, RuntimeError — never a
partial result.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import types

import pytest

from app.services import embeddings


def _index_of(text: str) -> int:
    """Fake vectors encode the text's own index, so the test can
    verify cross-batch ordering: texts are "chunk-<i>"."""
    return int(text.rsplit("-", 1)[1])


class _RecordingFastEmbed:
    calls = []
    fail_on_call = None  # 1-based call number that should raise

    def __init__(self, model_name=None):
        pass

    def embed(self, texts):
        type(self).calls.append(list(texts))
        if type(self).fail_on_call == len(type(self).calls):
            raise RuntimeError("simulated mid-encode failure")
        return [[float(_index_of(t))] * embeddings.EMBEDDING_DIM
                for t in texts]


class _RecordingSentenceTransformer:
    calls = []

    def __init__(self, model_name):
        pass

    def encode(self, texts, normalize_embeddings=True):
        type(self).calls.append(list(texts))
        return [[float(_index_of(t))] * embeddings.EMBEDDING_DIM
                for t in texts]


@pytest.fixture
def recording_runtimes(monkeypatch):
    embeddings._models.clear()
    embeddings._load_failed.clear()
    _RecordingFastEmbed.calls = []
    _RecordingFastEmbed.fail_on_call = None
    _RecordingSentenceTransformer.calls = []
    fe = types.ModuleType("fastembed")
    fe.TextEmbedding = _RecordingFastEmbed
    st = types.ModuleType("sentence_transformers")
    st.SentenceTransformer = _RecordingSentenceTransformer
    monkeypatch.setitem(sys.modules, "fastembed", fe)
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    monkeypatch.delenv("EMBEDDINGS_BACKEND", raising=False)
    monkeypatch.delenv("EMBED_BATCH_SIZE", raising=False)
    # No Gemini key: the auto chain must reach the local runtimes.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    yield fe, st
    embeddings._models.clear()
    embeddings._load_failed.clear()


def _texts(n):
    return [f"chunk-{i}" for i in range(n)]


def test_large_input_is_encoded_in_bounded_batches(recording_runtimes):
    # 169 texts = the chunk count of the page that crashed prod.
    vectors = embeddings.embed_texts(_texts(169))
    sizes = [len(c) for c in _RecordingFastEmbed.calls]
    assert sizes == [8] * 21 + [1]
    assert max(sizes) <= embeddings.DEFAULT_EMBED_BATCH_SIZE
    assert len(vectors) == 169
    assert [v[0] for v in vectors] == [float(i) for i in range(169)]


def test_small_input_is_one_batch(recording_runtimes):
    vectors = embeddings.embed_texts(_texts(3))
    assert [len(c) for c in _RecordingFastEmbed.calls] == [3]
    assert [v[0] for v in vectors] == [0.0, 1.0, 2.0]


def test_batch_size_is_env_overridable(recording_runtimes, monkeypatch):
    monkeypatch.setenv("EMBED_BATCH_SIZE", "4")
    vectors = embeddings.embed_texts(_texts(10))
    assert [len(c) for c in _RecordingFastEmbed.calls] == [4, 4, 2]
    assert [v[0] for v in vectors] == [float(i) for i in range(10)]


def test_sentence_transformers_path_is_batched_too(
        recording_runtimes, monkeypatch):
    monkeypatch.setitem(sys.modules, "fastembed", None)
    vectors = embeddings.embed_texts(_texts(40))
    assert [len(c) for c in _RecordingSentenceTransformer.calls] == \
        [8, 8, 8, 8, 8]
    assert [v[0] for v in vectors] == [float(i) for i in range(40)]


def test_mid_encode_failure_falls_through_to_next_backend(
        recording_runtimes):
    # Second batch blows up: no partial fastembed result may leak;
    # sentence-transformers re-encodes the full input instead.
    _RecordingFastEmbed.fail_on_call = 2
    vectors = embeddings.embed_texts(_texts(40))
    assert len(vectors) == 40
    assert [v[0] for v in vectors] == [float(i) for i in range(40)]
    assert [len(c) for c in _RecordingSentenceTransformer.calls] == \
        [8, 8, 8, 8, 8]


def test_mid_encode_failure_with_no_fallback_raises(
        recording_runtimes, monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    _RecordingFastEmbed.fail_on_call = 2
    with pytest.raises(RuntimeError):
        embeddings.embed_texts(_texts(40))


def test_typical_large_document_is_never_one_call(recording_runtimes):
    # ~130 chunks (a long chapter) must not reach the model as a
    # single ONNX batch; order is preserved across batches. The
    # local cap is 8: batches of 16 with uncapped threads still
    # OOM-killed the 512 MB instance (2026-12-29).
    vectors = embeddings.embed_texts(_texts(130))
    sizes = [len(c) for c in _RecordingFastEmbed.calls]
    assert sizes == [8] * 16 + [2]
    assert [v[0] for v in vectors] == [float(i) for i in range(130)]


def test_batch_size_env_cannot_disable_the_bound(
        recording_runtimes, monkeypatch):
    # Batching is a memory bound: an oversized EMBED_BATCH_SIZE is
    # clamped to MAX_EMBED_BATCH_SIZE, never honoured as one call.
    monkeypatch.setenv("EMBED_BATCH_SIZE", "1000")
    vectors = embeddings.embed_texts(_texts(70))
    sizes = [len(c) for c in _RecordingFastEmbed.calls]
    assert sizes == [8] * 8 + [6]
    assert max(sizes) <= embeddings.MAX_EMBED_BATCH_SIZE
    assert [v[0] for v in vectors] == [float(i) for i in range(70)]
