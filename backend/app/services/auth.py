"""Optional Supabase accounts (Batch 4, Gap 5).

StudyMind works anonymously against the legacy unowned (seeded/demo)
workspaces by default. When the operator sets ``SUPABASE_URL`` (the
StudyMind Supabase project),
the API additionally *accepts* a Supabase-issued access token in the
``Authorization: Bearer …`` header:

- The token is verified against the project's public JWKS
  (``{SUPABASE_URL}/auth/v1/.well-known/jwks.json``) with PyJWT —
  signature, expiry, issuer and the ``authenticated`` audience.
- A verified token yields the user's id (the JWT ``sub``), which the
  routers pass to the repositories as ``owner_id``: workspaces the
  user creates are stamped as theirs, their lists show their own
  plus the legacy unowned ones, and another user's workspace answers
  404 to them.
- No header, an unverifiable header, an expired token, or no
  ``SUPABASE_URL`` at all all mean "anonymous" (``owner_id`` is
  None). Anonymous callers may access only unowned workspaces
  (``owner_id IS NULL``) — never a signed-in user's private
  workspace. Omitting or invalidating the token must not widen
  access. Verification failure is never an API error.

There is no password handling here: sign-in happens directly
between the browser and Supabase Auth (frontend/src/auth.js); this
backend only ever sees access tokens and public keys. The JWKS is
fetched over HTTPS and cached for ``JWKS_CACHE_SECONDS``; a failed
refresh falls back to the last good copy, and with no copy at all
tokens simply do not verify (anonymous) rather than failing requests.
"""
from __future__ import annotations

import os
import time

import httpx
import jwt
from fastapi import Request

JWKS_CACHE_SECONDS = 600
_ALGORITHMS = ["RS256", "ES256"]

_jwks_cache: dict = {"fetched_at": 0.0, "keys": None}


def auth_enabled() -> bool:
    """Accounts are on exactly when the operator configured a
    Supabase project URL for this backend."""
    return bool(os.getenv("SUPABASE_URL"))


def _jwks_url() -> str:
    override = os.getenv("SUPABASE_JWKS_URL")
    if override:
        return override
    return (os.environ["SUPABASE_URL"].rstrip("/")
            + "/auth/v1/.well-known/jwks.json")


def _expected_issuer() -> str:
    return os.environ["SUPABASE_URL"].rstrip("/") + "/auth/v1"


def _fetch_jwks() -> dict:
    """GET the JWKS document. Kept as a single small function so the
    tests can serve a locally-generated JWKS through the exact code
    path production uses."""
    response = httpx.get(_jwks_url(), timeout=5.0)
    response.raise_for_status()
    return response.json()


def _signing_key(token: str):
    """The public key for this token's ``kid`` from the cached JWKS,
    refreshing the cache when stale. None when no key is available."""
    now = time.time()
    if (_jwks_cache["keys"] is None
            or now - _jwks_cache["fetched_at"] > JWKS_CACHE_SECONDS):
        try:
            _jwks_cache["keys"] = _fetch_jwks()
            _jwks_cache["fetched_at"] = now
        except Exception:
            if _jwks_cache["keys"] is None:
                return None
            # Stale copy beats none: keep serving the last good JWKS.
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.InvalidTokenError:
        return None
    try:
        jwk_set = jwt.PyJWKSet.from_dict(_jwks_cache["keys"])
    except Exception:
        return None
    for jwk in jwk_set.keys:
        if kid is None or jwk.key_id == kid:
            return jwk.key
    return None


def verify_access_token(token: str) -> str | None:
    """Verify a Supabase access token; return the user id (``sub``)
    or None. Never raises: any problem means "not signed in"."""
    if not token or not auth_enabled():
        return None
    key = _signing_key(token)
    if key is None:
        return None
    try:
        claims = jwt.decode(
            token, key, algorithms=_ALGORITHMS,
            audience="authenticated", issuer=_expected_issuer(),
            options={"require": ["exp", "sub"]},
        )
    except jwt.InvalidTokenError:
        return None
    sub = claims.get("sub")
    return sub if isinstance(sub, str) and sub else None


def current_user_id(request: Request) -> str | None:
    """FastAPI dependency: the verified caller's user id, or None
    for anonymous requests. None scopes access to unowned
    workspaces only (see the module docstring)."""
    if not auth_enabled():
        return None
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return verify_access_token(token.strip())


def reset_jwks_cache() -> None:
    """Test helper: drop the cached JWKS."""
    _jwks_cache["fetched_at"] = 0.0
    _jwks_cache["keys"] = None
