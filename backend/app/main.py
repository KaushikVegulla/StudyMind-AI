from __future__ import annotations

import json
import logging
import os

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .repositories import get_repository
from .routers import analytics, chat, documents, export, generate, workspaces
from .services.auth import current_user_id
from .services.rate_limit import RateLimiter

load_dotenv()

app = FastAPI(title="StudyMind AI", version="0.2.0",
              description="RAG-based AI study assistant - answers with page citations")

logger = logging.getLogger(__name__)

origins = (os.getenv("CORS_ORIGINS") or "http://localhost:5173").split(",")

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
# Per-IP token bucket on the endpoints that spend LLM quota or CPU:
# chat, generate and link ingestion (which spends network/CPU on
# a user-supplied URL). The limit is env-tunable (RATE_LIMIT_PER_MINUTE,
# default 60); 0 disables limiting.
def _rate_limit_per_minute() -> int:
    try:
        return int(os.getenv("RATE_LIMIT_PER_MINUTE") or 60)
    except ValueError:
        return 60


RATE_LIMITED_PREFIXES = ("/api/chat", "/api/generate",
                         "/api/documents/from-link")
rate_limiter = RateLimiter(_rate_limit_per_minute())


class RateLimitMiddleware:
    """Pure ASGI middleware: 429 with Retry-After when a client's
    bucket for the chat/generate endpoints is empty."""

    def __init__(self, app, limiter: RateLimiter = rate_limiter) -> None:
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.limiter.limit_per_minute <= 0:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith(RATE_LIMITED_PREFIXES):
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        key = client[0] if client else "unknown"
        if self.limiter.allow(key):
            await self.app(scope, receive, send)
            return
        retry_after = self.limiter.retry_after_seconds(key)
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
app.add_middleware(CORSMiddleware, allow_origins=origins,
                   allow_methods=["*"], allow_headers=["*"])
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
    return {"status": "ok", "service": "studymind-backend",
            "persistence": repo.name,
            "embeddings": embedder if embedder else "not_installed",
            "llm_provider": configured_provider() or "not_configured",
            # Counts are scoped to the caller (anonymous = zero)
            # so health cannot leak other tenants' totals.
            **repo.counts(owner_id=user_id)}
