"""Batch 4, runner-up 4: audio overview.

``POST /api/generate/audio-overview`` stores a narration script —
spoken-style prose, sanitised for speech (no markdown, no [S1]
citation markers, no URLs), length-bounded — under the generation
cache kind ``audio_overview``, with the labelled
``extractive_scaffold`` fallback (stored summary / summary scaffold)
when there is no LLM or its output is unusable.

``GET /api/export/audio-overview`` synthesises that stored script
to a WAV download via Gemini TTS. All network is mocked here: the
TTS HTTP call is faked at ``llm._post`` exactly like the vision
tests fake it, returning base64 PCM that must come back wrapped in
a valid stdlib WAV header. No script yet is an honest 400; a TTS
failure is an honest 503 JSON error — never a silent file.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import base64
import io
import struct
import wave

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository, reset_repository
from app.routers.generate import (AUDIO_SCRIPT_MAX_CHARS,
                                  _bound_script, _sanitise_script)
from app.services import auth, llm

client = TestClient(app)

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"

CHUNK_TEXT = (
    "A stack is a LIFO structure where push adds an item to the top "
    "and pop removes the top item again. Stacks are used for function "
    "call management, expression evaluation and undo mechanisms. "
    "Every operation on a stack runs in constant time."
)


@pytest.fixture(autouse=True)
def fresh_repo():
    reset_repository()
    llm._reset_provider_state()
    yield
    app.dependency_overrides.pop(auth.current_user_id, None)
    reset_repository()
    llm._reset_provider_state()


def _workspace_with_doc():
    repo = get_repository()
    ws = repo.create_workspace("Audio Test", "isolated", owner_id=TEST_USER_ID)
    doc = repo.create_document(ws["id"], "stacks.pdf", 1, [
        {"page": 1, "index": 0, "section": "Stack basics",
         "text": CHUNK_TEXT, "embedding": None},
    ])
    return repo, ws, doc


def _mock_llm(monkeypatch, reply):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "generate_text", lambda prompt, **kwargs: reply)


# A model reply with everything the sanitiser must strip: markdown
# emphasis and heading marks, a [S1] citation marker, a URL, a list
# marker — wrapped around real spoken sentences.
DIRTY_SCRIPT = (
    "# Overview\n"
    "Welcome to **stacks**, the friendliest data structure in your "
    "notes [S1]. A stack works on the last in, first out principle, "
    "so the item you push last is the one you pop first. You can "
    "read more at https://example.com/stacks if you like. "
    "- Push adds an item to the top of the stack.\n"
    "Pop removes that top item again, and both operations run in "
    "constant time, which is why stacks power function calls, "
    "expression evaluation and the undo button you rely on daily."
)


# -- script generation ---------------------------------------------------------

def test_llm_script_round_trip_is_sanitised(monkeypatch):
    _mock_llm(monkeypatch, DIRTY_SCRIPT)
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "llm"
    assert body["cached"] is False
    assert body["sources"] == [1]
    script = body["script"]
    assert len(script) >= 300
    assert "[S1]" not in script
    assert "http" not in script and "example.com" not in script
    assert "#" not in script and "*" not in script and "`" not in script
    assert "Welcome to stacks" in script
    assert "last in, first out" in script


def test_script_is_cached_on_second_call(monkeypatch):
    calls = {"n": 0}

    def counting_generate(prompt, **kwargs):
        calls["n"] += 1
        return DIRTY_SCRIPT

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "generate_text", counting_generate)
    _repo, ws, _doc = _workspace_with_doc()
    first = client.post("/api/generate/audio-overview",
                        json={"workspace_id": ws["id"]}).json()
    second = client.post("/api/generate/audio-overview",
                         json={"workspace_id": ws["id"]}).json()
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["script"] == first["script"]
    assert calls["n"] == 1


def test_short_llm_output_falls_back_to_scaffold(monkeypatch):
    _mock_llm(monkeypatch, "Stacks are LIFO. That is all.")
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    # The scaffold is built from the chunks themselves, not invented.
    assert "LIFO structure" in body["script"]


def test_no_llm_uses_labelled_scaffold(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    assert "LIFO structure" in body["script"]


def test_scaffold_prefers_a_stored_summary(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    repo, ws, _doc = _workspace_with_doc()
    repo.save_generated(ws["id"], None, "summary", 5, {
        "summary": "Stacks in one breath: push on top, pop from the "
                   "top, everything in constant time.",
        "mode": "llm", "sources": [1]}, owner_id=TEST_USER_ID)
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    body = r.json()
    assert body["mode"] == "extractive_scaffold"
    assert body["script"].startswith("Stacks in one breath")


def test_overlong_script_is_bounded_at_a_sentence_end(monkeypatch):
    sentence = "Stacks keep the most recent item on top. "
    _mock_llm(monkeypatch, sentence * 300)  # ~12,300 chars
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    script = r.json()["script"]
    assert len(script) <= AUDIO_SCRIPT_MAX_CHARS
    assert script.endswith(".")


def test_sanitiser_strips_markers_urls_and_markdown():
    dirty = ("## Title\n- First *point* with [S2] and "
             "https://x.dev/a plus `code`.\n1. Second point.")
    clean = _sanitise_script(dirty)
    assert clean == "Title First point with and plus code. Second point."
    assert _bound_script("x" * (AUDIO_SCRIPT_MAX_CHARS + 10)) == \
        "x" * AUDIO_SCRIPT_MAX_CHARS


def test_audio_overview_respects_workspace_ownership():
    repo = get_repository()
    ws = repo.create_workspace("Someone Elses", "owned", owner_id=USER_B)
    repo.create_document(ws["id"], "theirs.pdf", 1, [
        {"page": 1, "index": 0, "text": CHUNK_TEXT, "embedding": None}])

    app.dependency_overrides[auth.current_user_id] = lambda: USER_A
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 404
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 404

    app.dependency_overrides[auth.current_user_id] = lambda: USER_B
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 200


# -- WAV synthesis ---------------------------------------------------------------

PCM_FRAMES = 4800
PCM = struct.pack("<" + "h" * PCM_FRAMES,
                  *([1200, -1200] * (PCM_FRAMES // 2)))


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _mock_tts(monkeypatch, mime_type="audio/L16;codec=pcm;rate=24000",
              pcm=PCM):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    seen = {}

    def fake_post(url, headers=None, payload=None, **kwargs):
        seen["url"] = url
        seen["payload"] = payload
        return _FakeResponse({"candidates": [{"content": {"parts": [
            {"inlineData": {
                "mimeType": mime_type,
                "data": base64.b64encode(pcm).decode("ascii")}}]}}]})

    monkeypatch.setattr(llm, "_post", fake_post)
    return seen


def _seed_script(repo, ws, document_id=None):
    repo.save_generated(ws["id"], document_id, "audio_overview", 5, {
        "script": "A stack is a last in, first out structure.",
        "mode": "llm", "sources": [1], "document_id": document_id},
        owner_id=TEST_USER_ID)


def test_wav_download_wraps_the_tts_pcm(monkeypatch):
    repo, ws, _doc = _workspace_with_doc()
    _seed_script(repo, ws)
    seen = _mock_tts(monkeypatch)
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    filename = r.headers["content-disposition"]
    assert 'filename="studymind-audio-overview-audio-test.wav"' in filename
    # The TTS request went to the configured model with a voice.
    assert "gemini-2.5-flash-preview-tts" in seen["url"]
    config = seen["payload"]["generationConfig"]
    assert config["responseModalities"] == ["AUDIO"]
    assert config["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"][
        "voiceName"]
    with wave.open(io.BytesIO(r.content), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 24000
        assert wav.getnframes() == PCM_FRAMES
        assert wav.readframes(PCM_FRAMES) == PCM


def test_wav_uses_the_rate_from_the_tts_mime_type(monkeypatch):
    repo, ws, _doc = _workspace_with_doc()
    _seed_script(repo, ws)
    _mock_tts(monkeypatch, mime_type="audio/L16;codec=pcm;rate=16000")
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 200
    with wave.open(io.BytesIO(r.content), "rb") as wav:
        assert wav.getframerate() == 16000


def test_wav_defaults_to_24000_when_the_mime_type_has_no_rate(monkeypatch):
    repo, ws, _doc = _workspace_with_doc()
    _seed_script(repo, ws)
    _mock_tts(monkeypatch, mime_type="audio/L16")
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 200
    with wave.open(io.BytesIO(r.content), "rb") as wav:
        assert wav.getframerate() == 24000


def test_generate_then_download_end_to_end(monkeypatch):
    _mock_llm(monkeypatch, DIRTY_SCRIPT)
    _repo, ws, _doc = _workspace_with_doc()
    r = client.post("/api/generate/audio-overview",
                    json={"workspace_id": ws["id"]})
    assert r.status_code == 200
    _mock_tts(monkeypatch)
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")


def test_download_without_a_script_is_an_honest_400(monkeypatch):
    _mock_tts(monkeypatch)
    _repo, ws, _doc = _workspace_with_doc()
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 400
    assert "generate" in r.json()["detail"].lower()


def test_tts_failure_is_an_honest_503_not_a_file(monkeypatch):
    repo, ws, _doc = _workspace_with_doc()
    _seed_script(repo, ws)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(llm, "_sleep", lambda seconds: None)

    def failing_post(url, headers=None, payload=None, **kwargs):
        raise RuntimeError("tts down")

    monkeypatch.setattr(llm, "_post", failing_post)
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/json")
    assert "AI voice is unavailable" in r.json()["detail"]


def test_tts_unconfigured_is_an_honest_503(monkeypatch):
    repo, ws, _doc = _workspace_with_doc()
    _seed_script(repo, ws)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    r = client.get("/api/export/audio-overview",
                   params={"workspace_id": ws["id"]})
    assert r.status_code == 503
    assert "AI voice is unavailable" in r.json()["detail"]


def test_pcm_rate_parsing():
    assert llm._parse_pcm_rate("audio/L16;codec=pcm;rate=16000") == 16000
    assert llm._parse_pcm_rate("audio/L16; rate=44100") == 44100
    assert llm._parse_pcm_rate("audio/L16") == 24000
    assert llm._parse_pcm_rate("audio/L16;rate=fast") == 24000
    assert llm._parse_pcm_rate(None) == 24000
