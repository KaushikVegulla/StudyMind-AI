from __future__ import annotations

import json
import logging
import os
import re
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .repositories import get_repository
from .routers import analytics, chat, documents, export, generate, workspaces
from .services.auth import current_user_id, verify_access_token
from .services.rate_limit import RateLimiter

load_dotenv()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    # Release the Postgres pool on shutdown instead of leaving
    # connections for the database to time out.
    try:
        get_repository().close()
    except Exception:
        logger.exception("Repository close failed on shutdown")


app = FastAPI(title="StudyMind AI", version="0.2.0",
              description="RAG-based AI study assistant - answers with page citations",
              lifespan=lifespan)


def parse_cors_origins(raw: str | None) -> list[str]:
    """Exact CORS origins from the environment: whitespace around
    entries is stripped (a pasted "https://a, https://b" list
    otherwise silently never matches the second origin), empties
    dropped, duplicates removed. No wildcards are invented here —
    an origin is allowed only if it is listed."""
    seen: list[str] = []
    for entry in (raw or "").split(","):
        origin = entry.strip().rstrip("/")
        if origin and origin not in seen:
            seen.append(origin)
    return seen or ["http://localhost:5173"]


origins = parse_cors_origins(os.getenv("CORS_ORIGINS"))

# -- security headers -----------------------------------------------------
# Applied to every response, including errors. The CSP is restrictive
# because this service only ever returns JSON (and API docs): nothing
# it serves should load or be framed by anything.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


class SecurityHeadersMiddleware:
    """Pure ASGI middleware: stamp the security headers on the way out."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                present = {k.lower() for k, _ in headers}
                for name, value in SECURITY_HEADERS.items():
                    if name.lower().encode() not in present:
                        headers.append((name.lower().encode(),
                                        value.encode()))
            await send(message)

        await self.app(scope, receive, send_with_headers)


# -- unhandled errors -------------------------------------------------------
# An unhandled exception must still answer in the API's JSON shape.
# Starlette's own 500 handling (ServerErrorMiddleware, and an
# exception_handler(Exception)) sits OUTSIDE every user middleware,
# so a response produced there carries no CORS headers — the
# browser then reports a CORS failure and hides the real 500.
# This middleware therefore sits INSIDE the CORS middleware (see
# the add_middleware order at the bottom): it catches unhandled
# exceptions from the routers, logs them server-side with the
# traceback, and answers a plain JSON 500 that CORS and the
# security headers then stamp on the way out. No internal detail
# (exception text, paths, SQL) ever reaches the client.
class JsonServerErrorMiddleware:
    """Pure ASGI middleware: unhandled exception -> JSON 500."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            logger.exception(
                "Unhandled error handling %s %s",
                scope.get("method", "?"), scope.get("path", "?"))
            if response_started:
                # Headers (and possibly part of the body) are
                # already on the wire; a fresh 500 cannot replace
                # them, so let the server abort the response.
                raise
            body = json.dumps(
                {"detail": "Internal server error"}).encode()
            await send({
                "type": "http.response.start",
                "status": 500,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            })
            await send({"type": "http.response.body", "body": body})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request,
                                      exc: Exception) -> JSONResponse:
    """Backstop for errors raised OUTSIDE JsonServerErrorMiddleware
    (in the CORS/security middleware themselves): still JSON, still
    no internal detail, still logged. Router errors never reach
    here — the middleware inside CORS answers those so the 500
    carries CORS headers."""
    logger.exception("Unhandled error handling %s %s",
                     request.method, request.url.path)
    return JSONResponse(status_code=500,
                        content={"detail": "Internal server error"})


# -- rate limiting ----------------------------------------------------------
# Token buckets on the endpoints that spend LLM quota, CPU or
# bandwidth: chat, generate, document upload/link/retry-embeddings
# (embedding quota + extraction CPU) and audio export (TTS quota,
# re-synthesised per download). Each endpoint group has its own
# bucket per identity, so a burst of uploads cannot starve chat.
# Identity is the verified signed-in user's id (JWT ``sub`` via
# the cached-JWKS verifier) when a valid Bearer token is present,
# so token refresh keeps the same bucket and a forged/rotating
# Authorization header cannot mint fresh buckets; missing or
# invalid tokens fall back to the client IP. Behind Render's
# proxy that IP comes from uvicorn --proxy-headers (render.yaml)
# with forwarded-allow-ips='*', which trusts the leftmost
# X-Forwarded-For entry — client-supplied entries survive proxy
# appending, so the anonymous IP bucket is spoofable by header
# rotation and the verified-user bucket is the primary defence
# (docs/SECURITY.md). Limits are
# env-tunable: RATE_LIMIT_PER_MINUTE (default 60) for every group,
# with RATE_LIMIT_UPLOAD_PER_MINUTE / RATE_LIMIT_AUDIO_PER_MINUTE
# overrides; 0 disables a group.
def _env_limit(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def _rate_limit_per_minute() -> int:
    return _env_limit("RATE_LIMIT_PER_MINUTE", 60)


_BASE_LIMIT = _rate_limit_per_minute()
RATE_LIMITERS = {
    "chat": RateLimiter(_BASE_LIMIT),
    "generate": RateLimiter(_BASE_LIMIT),
    "upload": RateLimiter(
        _env_limit("RATE_LIMIT_UPLOAD_PER_MINUTE", _BASE_LIMIT)),
    "audio": RateLimiter(
        _env_limit("RATE_LIMIT_AUDIO_PER_MINUTE", _BASE_LIMIT)),
}
# Back-compat name: the chat limiter.
rate_limiter = RATE_LIMITERS["chat"]

# (methods or None for any, path prefix, group). Document reads
# (GET list) stay unlimited; only the expensive writes limit.
RATE_LIMIT_RULES = (
    (None, "/api/chat", "chat"),
    (None, "/api/generate", "generate"),
    ({"POST"}, "/api/documents/upload", "upload"),
    ({"POST"}, "/api/documents/from-link", "upload"),
    ({"GET"}, "/api/export/audio-overview", "audio"),
)
_RETRY_EMBEDDINGS_RE = re.compile(
    r"^/api/documents/[^/]+/retry-embeddings$")


def _rate_limit_group(method: str, path: str) -> str | None:
    for methods, prefix, group in RATE_LIMIT_RULES:
        if path.startswith(prefix) and \
                (methods is None or method in methods):
            return group
    if method == "POST" and _RETRY_EMBEDDINGS_RE.match(path):
        return "upload"
    return None


def _rate_limit_identity(scope) -> str:
    for name, value in scope.get("headers") or []:
        if name.lower() != b"authorization" or not value:
            continue
        scheme, _, token = value.decode("latin-1").partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            user_id = verify_access_token(token.strip())
            if user_id:
                return f"user:{user_id}"
        break
    client = scope.get("client")
    return f"ip:{client[0]}" if client else "ip:unknown"


class RateLimitMiddleware:
    """Pure ASGI middleware: 429 with Retry-After when the
    caller's bucket for this endpoint group is empty."""

    def __init__(self, app, limiter: RateLimiter | None = None,
                 limiters: dict | None = None) -> None:
        self.app = app
        # Tests inject one limiter for every group.
        self.limiters = limiters or (
            {group: limiter for group in RATE_LIMITERS}
            if limiter is not None else RATE_LIMITERS)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        group = _rate_limit_group(scope.get("method", ""),
                                  scope.get("path", ""))
        limiter = self.limiters.get(group) if group else None
        if limiter is None or limiter.limit_per_minute <= 0:
            await self.app(scope, receive, send)
            return
        # Group in the key too: buckets stay separate even if
        # groups ever share one limiter instance.
        identity = await run_in_threadpool(_rate_limit_identity, scope)
        key = f"{group}:{identity}"
        if limiter.allow(key):
            await self.app(scope, receive, send)
            return
        retry_after = limiter.retry_after_seconds(key)
        body = json.dumps(
            {"detail": "Rate limit exceeded. Slow down and retry."}).encode()
        await send({
            "type": "http.response.start",
            "status": 429,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"retry-after", str(retry_after).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


# Middleware order (first added = innermost, last added =
# outermost; requests travel outermost-first):
#   SecurityHeaders -> CORS -> JsonServerError -> RateLimit -> app
# Security headers stamp every response including errors; CORS
# wraps the error/rate-limit responses so a 429 or a JSON 500
# carries CORS headers instead of looking like a CORS failure in
# the browser; the JSON-500 catcher sits inside CORS for exactly
# that reason (Starlette's ServerErrorMiddleware is outermost of
# all and cannot provide it).
app.add_middleware(RateLimitMiddleware)
app.add_middleware(JsonServerErrorMiddleware)
app.add_middleware(
    CORSMiddleware, allow_origins=origins,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    # The frontend reads the download filename cross-origin.
    expose_headers=["Content-Disposition"],
    max_age=600)
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(workspaces.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(generate.router, prefix="/api")
app.include_router(analytics.router, prefix="/api")
app.include_router(export.router, prefix="/api")


@app.get("/health")
def health(user_id: str | None = Depends(current_user_id)):
    from .services.embeddings import active_embedder_name
    from .services.llm import configured_provider

    repo = get_repository()
    embedder = active_embedder_name()
    base = {"service": "studymind-backend",
            "persistence": repo.name,
            "embeddings": embedder if embedder else "not_installed",
            "llm_provider": configured_provider() or "not_configured"}
    try:
        # Counts are scoped to the caller (anonymous = zero)
        # so health cannot leak other tenants' totals.
        counts = repo.counts(owner_id=user_id)
    except Exception:
        # Database unreachable / pool exhausted: say so honestly
        # with a 503 degraded body (no internal detail), instead
        # of a generic 500 that looks like an app bug. Render's
        # health check then also sees the instance as unhealthy.
        logger.exception("Health check could not reach the database")
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", **base,
                     "workspaces": 0, "documents": 0, "chunks": 0})
    return {"status": "ok", **base, **counts}
