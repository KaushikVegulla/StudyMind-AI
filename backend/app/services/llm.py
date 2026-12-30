"""LLM providers: Gemini and Groq free tiers, called over plain HTTPS.

Design rules:

- No SDKs: both providers are one POST via httpx, so the backend stays
  light and the provider can be swapped with env vars only.
- Keys come from the environment (``GEMINI_API_KEY`` / ``GROQ_API_KEY``)
  and are never logged or returned.
- Every failure returns ``None``. Callers then fall back to the labelled
  extractive mode — the app never invents an "LLM" answer when the LLM
  did not actually answer.

Quota armour (free tiers are the scarcest resource this app has):

- **Provider chain.** Providers are tried in order — the configured
  ``LLM_PROVIDER`` first, then the other provider when it also has a
  key — before giving up to the extractive fallback. With default
  settings that is Gemini, then Groq, then extractive.
- **Retry with backoff.** A provider call that fails with a retryable
  error (HTTP 429, HTTP 5xx, timeouts, transport errors) is retried
  up to ``LLM_MAX_ATTEMPTS`` times (default 3) with exponential
  backoff plus jitter (base ``LLM_RETRY_BASE_SECONDS``, default 0.5).
- **Cooldown.** After ``LLM_COOLDOWN_THRESHOLD`` consecutive failed
  calls (default 3), a provider is skipped entirely for
  ``LLM_COOLDOWN_SECONDS`` (default 60) so a dead or rate-limited
  provider stops adding latency to every request; the next provider
  in the chain is used instead. A success resets the counter.

Sleeping and the clock are module-level indirections (``_sleep``,
``_now``) so tests run instantly with fakes.
"""
from __future__ import annotations

import base64
import os
import random
import ssl
import sys
import time

import httpx

TIMEOUT_SECONDS = 30.0

_sleep = time.sleep
_now = time.monotonic


def _jitter(delay: float) -> float:
    return random.uniform(0, delay * 0.25)


def _max_attempts() -> int:
    try:
        return max(1, int(os.getenv("LLM_MAX_ATTEMPTS") or 3))
    except ValueError:
        return 3


def _retry_base_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("LLM_RETRY_BASE_SECONDS") or 0.5))
    except ValueError:
        return 0.5


def _cooldown_threshold() -> int:
    try:
        return max(1, int(os.getenv("LLM_COOLDOWN_THRESHOLD") or 3))
    except ValueError:
        return 3


def _cooldown_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("LLM_COOLDOWN_SECONDS") or 60))
    except ValueError:
        return 60.0


# Per-provider consecutive-failure counts and cooldown deadlines.
_provider_state: dict[str, dict] = {
    "gemini": {"failures": 0, "cooldown_until": 0.0},
    "groq": {"failures": 0, "cooldown_until": 0.0},
}


def _reset_provider_state() -> None:
    """Test helper: clear failure counts and cooldowns."""
    for state in _provider_state.values():
        state["failures"] = 0
        state["cooldown_until"] = 0.0


def _in_cooldown(provider: str) -> bool:
    return _now() < _provider_state[provider]["cooldown_until"]


def _record_success(provider: str) -> None:
    _provider_state[provider]["failures"] = 0


def _record_failure(provider: str) -> None:
    state = _provider_state[provider]
    state["failures"] += 1
    if state["failures"] >= _cooldown_threshold():
        state["cooldown_until"] = _now() + _cooldown_seconds()
        state["failures"] = 0
        print(f"[llm] {provider} entered cooldown for "
              f"{_cooldown_seconds():.0f}s after repeated failures",
              file=sys.stderr)


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code if exc.response is not None else 0
        return status == 429 or status >= 500
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _remaining(deadline: float | None) -> float | None:
    return None if deadline is None else deadline - _now()


def _timeout_for(deadline: float | None, cap: float) -> float:
    """Per-call HTTP timeout honouring an overall deadline, so a
    chain of models/providers/retries can never outlive the
    caller's budget (the quiz route's 90s vs the client's 120s)."""
    remaining = _remaining(deadline)
    if remaining is None:
        return cap
    if remaining <= 0:
        raise httpx.TimeoutException("LLM deadline exceeded")
    return min(cap, remaining)


def _call_with_retry(provider: str, fn,
                     deadline: float | None = None) -> str | None:
    """Run one provider call with retry/backoff. Returns the call's
    result; re-raises the last exception when attempts are exhausted
    or the error is not retryable. With a deadline, retries stop
    when too little budget remains for another attempt."""
    attempts = _max_attempts()
    for attempt in range(attempts):
        try:
            result = fn()
        except Exception as exc:
            remaining = _remaining(deadline)
            if attempt < attempts - 1 and _is_retryable(exc) \
                    and (remaining is None or remaining > 5):
                delay = _retry_base_seconds() * (2 ** attempt)
                _sleep(delay + _jitter(delay))
                continue
            _record_failure(provider)
            raise
        if result is not None:
            _record_success(provider)
        return result
    return None  # pragma: no cover - loop always returns or raises


def _post(url: str, headers: dict, payload: dict,
          timeout: float = TIMEOUT_SECONDS) -> httpx.Response:
    """POST JSON with deployment-proof networking.

    - ``trust_env=False``: httpx crashes on some platforms' NO_PROXY values
      (bracketed IPv6 entries) — a backend should not depend on them anyway.
    - An explicit HTTPS_PROXY is honoured when the host sets one.
    - TLS verification uses the system CA store, not httpx's bundled one,
      so corporate/egress proxies with their own CA keep working.
    """
    kwargs: dict = {
        "headers": headers,
        "json": payload,
        "timeout": timeout,
        "trust_env": False,
        "verify": ssl.create_default_context(),
    }
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.post(url, **kwargs)


def configured_provider() -> str | None:
    provider = (os.getenv("LLM_PROVIDER") or "gemini").lower()
    if provider == "gemini" and os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if provider == "groq" and os.getenv("GROQ_API_KEY"):
        return "groq"
    # If only one key exists, use that provider regardless of the label.
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if os.getenv("GROQ_API_KEY"):
        return "groq"
    return None


def _provider_has_key(provider: str) -> bool:
    return bool(os.getenv("GEMINI_API_KEY") if provider == "gemini"
                else os.getenv("GROQ_API_KEY"))


def provider_chain() -> list[str]:
    """Providers to try, in order: the configured provider first,
    then the other one when it has a key. Empty when nothing is
    configured."""
    first = configured_provider()
    if first is None:
        return []
    chain = [first]
    for other in ("gemini", "groq"):
        if other != first and _provider_has_key(other):
            chain.append(other)
    return chain


def _gemini_models() -> list[str]:
    """Models to try, in order. Free-tier availability shifts: older models
    get retired for new keys (gemini-2.0/2.5-flash returned 404 for a key
    created in Nov 2026) and flash models regularly answer 503 under load,
    so one hard-coded model is brittle. Verified working for new keys on
    18 Nov 2026: gemini-3.5-flash."""
    primary = os.getenv("GEMINI_MODEL") or "gemini-3.5-flash"
    fallbacks = ["gemini-3.8-flash", "gemini-flash-latest"]
    return [primary] + [m for m in fallbacks if m != primary]


def _call_gemini(prompt: str, deadline: float | None = None) -> str | None:
    last_exc: Exception | None = None
    for model in _gemini_models():
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent")
        try:
            resp = _post(
                url,
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                payload={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2},
                },
                timeout=_timeout_for(deadline, 30.0),  # per-model cap, deadline-bound
            )
            resp.raise_for_status()
        except Exception as exc:  # 404 retired model / 503 demand / network
            last_exc = exc
            continue
        data = resp.json()
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip() or None
    if last_exc:
        raise last_exc
    return None


def _call_groq(prompt: str, deadline: float | None = None) -> str | None:
    model = os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile"
    resp = _post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
        payload={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        },
        timeout=_timeout_for(deadline, TIMEOUT_SECONDS),
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip() or None


_CALLERS = {"gemini": _call_gemini, "groq": _call_groq}


# -- vision (image input, used by services/ocr.py) ------------------------------
#
# Gemini's flash models are multimodal: the same generateContent call
# takes an ``inline_data`` image part next to the text prompt. Groq is
# only used for vision when its configured model is actually a vision
# model — the text default (llama-3.3-70b-versatile) cannot see images,
# and pretending otherwise would silently produce invented text.

_GROQ_VISION_MODEL_HINTS = ("vision", "llama-4")


def _groq_model_is_vision() -> bool:
    model = (os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile").lower()
    return any(hint in model for hint in _GROQ_VISION_MODEL_HINTS)


def vision_provider_available() -> bool:
    """True when at least one provider in the chain can accept images:
    Gemini (always multimodal), or Groq with a vision model configured."""
    for provider in provider_chain():
        if provider == "gemini":
            return True
        if provider == "groq" and _groq_model_is_vision():
            return True
    return False


def _call_gemini_vision(prompt: str, image_bytes: bytes,
                        mime_type: str) -> str | None:
    image_part = {"inline_data": {
        "mime_type": mime_type,
        "data": base64.b64encode(image_bytes).decode("ascii")}}
    last_exc: Exception | None = None
    for model in _gemini_models():
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent")
        try:
            resp = _post(
                url,
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                payload={
                    "contents": [{"parts": [{"text": prompt}, image_part]}],
                    "generationConfig": {"temperature": 0.1},
                },
                timeout=60.0,  # images are slower than text-only calls
            )
            resp.raise_for_status()
        except Exception as exc:  # 404 retired model / 503 demand / network
            last_exc = exc
            continue
        data = resp.json()
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip() or None
    if last_exc:
        raise last_exc
    return None


def _call_groq_vision(prompt: str, image_bytes: bytes,
                      mime_type: str) -> str | None:
    if not _groq_model_is_vision():
        return None  # configured Groq model cannot see images; skip honestly
    model = os.getenv("GROQ_MODEL")
    data_uri = (f"data:{mime_type};base64,"
                f"{base64.b64encode(image_bytes).decode('ascii')}")
    resp = _post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
        payload={
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_uri}},
            ]}],
            "temperature": 0.1,
        },
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip() or None


_VISION_CALLERS = {"gemini": _call_gemini_vision, "groq": _call_groq_vision}


def generate_vision(prompt: str, image_bytes: bytes,
                    mime_type: str) -> str | None:
    """Run a prompt + one image on the provider chain, with the same
    retry/backoff and cooldown discipline as ``generate_text``.
    None = no vision-capable provider configured, or every attempt
    failed — callers must treat that as "could not read the image",
    never as licence to invent the content."""
    for provider in provider_chain():
        if _in_cooldown(provider):
            print(f"[llm] {provider} skipped (cooldown)", file=sys.stderr)
            continue
        caller = _VISION_CALLERS[provider]
        try:
            result = _call_with_retry(
                provider,
                lambda caller=caller: caller(prompt, image_bytes, mime_type))
        except Exception as exc:  # network, quota, bad key, bad shape
            print(f"[llm] {provider} vision call failed: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        if result is not None:
            return result
    return None


# -- speech (text-to-speech, used by routers/export.py) -------------------------
#
# Gemini's dedicated TTS models answer generateContent with an audio
# part instead of text when the request sets ``responseModalities``
# to AUDIO plus a ``speechConfig`` voice. The audio comes back as raw
# PCM16 — mime type ``audio/L16;codec=pcm;rate=<hz>`` — and the
# caller wraps it in a WAV header. Gemini-only: Groq exposes no
# speech endpoint to this app, and synthesising with anything else
# would mean faking the artefact.

def _tts_model() -> str:
    return os.getenv("GEMINI_TTS_MODEL") or "gemini-2.5-flash-preview-tts"


def _tts_voice() -> str:
    return os.getenv("GEMINI_TTS_VOICE") or "Kore"


def _parse_pcm_rate(mime_type: str | None) -> int:
    """Sample rate from a TTS mime type like
    ``audio/L16;codec=pcm;rate=24000``; 24000 when the parameter is
    absent or unparseable (the TTS models' usual rate)."""
    if mime_type:
        for part in mime_type.split(";"):
            part = part.strip()
            if part.startswith("rate="):
                try:
                    return int(part[len("rate="):])
                except ValueError:
                    break
    return 24000


def _call_gemini_tts(script: str) -> tuple[bytes, int] | None:
    resp = _post(
        (f"https://generativelanguage.googleapis.com/v1beta/models/"
         f"{_tts_model()}:generateContent"),
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        payload={
            "contents": [{"parts": [{"text": script}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig":
                                                 {"voiceName": _tts_voice()}}},
            },
        },
        timeout=60.0,  # synthesis is slower than a text reply
    )
    resp.raise_for_status()
    data = resp.json()
    parts = data["candidates"][0]["content"]["parts"]
    for part in parts:
        inline = part.get("inlineData") or part.get("inline_data")
        if inline and inline.get("data"):
            pcm = base64.b64decode(inline["data"])
            if pcm:
                return pcm, _parse_pcm_rate(
                    inline.get("mimeType") or inline.get("mime_type"))
    return None


def generate_speech(script: str) -> tuple[bytes, int] | None:
    """Synthesise a narration script to (PCM16 bytes, sample rate)
    via Gemini TTS, under the same retry/backoff and cooldown
    discipline as the text calls. None = no Gemini key configured,
    Gemini in cooldown, or synthesis failed — callers must report
    the AI voice as unavailable, never serve a silent or fake file."""
    if not os.getenv("GEMINI_API_KEY"):
        return None
    if _in_cooldown("gemini"):
        print("[llm] gemini skipped (cooldown)", file=sys.stderr)
        return None
    try:
        return _call_with_retry("gemini", lambda: _call_gemini_tts(script))
    except Exception as exc:  # network, quota, bad key, bad shape
        print(f"[llm] gemini TTS call failed: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def generate_text(prompt: str,
                  deadline_seconds: float | None = None) -> str | None:
    """Run a prompt on the provider chain (configured provider, then
    the other, each with retry/backoff and cooldown — see the module
    docstring). None = not configured or every provider failed
    (details go to stderr, never to the user as a fake answer).

    ``deadline_seconds`` bounds the WHOLE chain — models, retries
    and provider fallback share one budget. Without it the worst
    case was 3 Gemini models x 30s x 3 attempts + Groq retries,
    far past any client timeout; generation routes pass 90s so a
    labelled fallback answers before the client's 120s deadline."""
    deadline = None if deadline_seconds is None \
        else _now() + deadline_seconds
    for provider in provider_chain():
        remaining = _remaining(deadline)
        if remaining is not None and remaining <= 0:
            break
        if _in_cooldown(provider):
            print(f"[llm] {provider} skipped (cooldown)", file=sys.stderr)
            continue
        try:
            result = _call_with_retry(
                provider,
                lambda provider=provider: _CALLERS[provider](prompt, deadline),
                deadline=deadline)
        except Exception as exc:  # network, quota, bad key, bad shape
            print(f"[llm] {provider} call failed: "
                  f"{type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        if result is not None:
            return result
    return None


def generate_answer(question: str, context_chunks: list[dict],
                    style: str = "standard",
                    deadline_seconds: float | None = None) -> str | None:
    """Answer a question grounded only in the retrieved chunks.
    ``style`` is one of rag.ANSWER_STYLES and only changes the prompt's
    style instruction; grounding and citations are unchanged."""
    from .rag import build_prompt

    if configured_provider() is None:
        return None
    return generate_text(build_prompt(question, context_chunks, style=style),
                         deadline_seconds=deadline_seconds)
