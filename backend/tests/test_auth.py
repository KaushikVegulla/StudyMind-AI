"""Batch 4 Gap 5: optional Supabase accounts.

The contract under test (services/auth.py + the repositories'
owner_id rules):

- No SUPABASE_URL (the default) or no/invalid/expired token means
  anonymous, and anonymous behaviour is byte-for-byte the
  pre-accounts behaviour — never an error.
- A verified token's ``sub`` stamps workspaces its owner creates;
  lists show own + legacy unowned workspaces; another user's
  workspace is a 404 to them everywhere (get, delete, upload, chat).

Tokens are minted locally: an RSA keypair is generated in-test and
its public half is served as a JWKS through the same fetch function
production uses (monkeypatched — no network), so verification runs
the real PyJWT path end to end.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import base64
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import app
from app.repositories import reset_repository
from app.services import auth

client = TestClient(app)

SUPABASE_URL = "https://projref.supabase.co"
ISSUER = SUPABASE_URL + "/auth/v1"
KID = "test-key-1"
USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    numbers = key.public_key().public_numbers()

    def b64u(n: int) -> str:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    jwk = {"kty": "RSA", "kid": KID, "use": "sig", "alg": "RS256",
           "n": b64u(numbers.n), "e": b64u(numbers.e)}
    return pem, jwk


PRIVATE_PEM, JWK = _keypair()
OTHER_PEM, _ = _keypair()


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    """Accounts on, JWKS served locally, fresh repository per test."""
    reset_repository()
    auth.reset_jwks_cache()
    monkeypatch.setenv("SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setattr(auth, "_fetch_jwks", lambda: {"keys": [JWK]})
    yield
    reset_repository()
    auth.reset_jwks_cache()


def _mint(sub: str, *, key: str = PRIVATE_PEM, kid: str = KID,
          audience: str = "authenticated", issuer: str = ISSUER,
          expires: timedelta = timedelta(hours=1)) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": sub, "aud": audience, "iss": issuer,
               "iat": now, "exp": now + expires, "role": "authenticated"}
    return jwt.encode(payload, key, algorithm="RS256",
                      headers={"kid": kid})


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _create(token: str | None = None, name: str = "Mine"):
    headers = _bearer(token) if token else {}
    r = client.post("/api/workspaces", headers=headers,
                    json={"name": name, "description": ""})
    assert r.status_code == 201, r.text
    return r.json()


# -- token verification, unit level -------------------------------------

def test_verify_valid_token_returns_sub():
    assert auth.verify_access_token(_mint(USER_A)) == USER_A


def test_verify_rejects_wrong_signature():
    forged = _mint(USER_A, key=OTHER_PEM)
    assert auth.verify_access_token(forged) is None


def test_verify_rejects_expired_token():
    expired = _mint(USER_A, expires=timedelta(minutes=-5))
    assert auth.verify_access_token(expired) is None


def test_verify_rejects_wrong_audience_and_issuer():
    assert auth.verify_access_token(_mint(USER_A, audience="anon")) is None
    assert auth.verify_access_token(
        _mint(USER_A, issuer="https://evil.example.co/auth/v1")) is None


def test_verify_rejects_unknown_kid_and_garbage():
    assert auth.verify_access_token(_mint(USER_A, kid="no-such-key")) is None
    assert auth.verify_access_token("not-a-jwt") is None
    assert auth.verify_access_token("") is None


# -- API behaviour --------------------------------------------------------

def test_create_stamps_owner_and_owner_can_access():
    ws = _create(_mint(USER_A), "A's workspace")
    assert ws["owner_id"] == USER_A
    r = client.get(f"/api/workspaces/{ws['id']}",
                   headers=_bearer(_mint(USER_A)))
    assert r.status_code == 200
    assert r.json()["id"] == ws["id"]


def test_list_shows_own_plus_legacy_but_not_other_users():
    legacy = client.get("/api/workspaces").json()
    assert legacy and all(w["owner_id"] is None for w in legacy)
    mine = _create(_mint(USER_A), "A only")
    _create(_mint(USER_B), "B only")

    a_list = client.get("/api/workspaces",
                        headers=_bearer(_mint(USER_A))).json()
    a_ids = {w["id"] for w in a_list}
    assert mine["id"] in a_ids
    assert {w["id"] for w in legacy} <= a_ids
    assert all(w["owner_id"] in (None, USER_A) for w in a_list)


def test_other_users_workspace_is_404_everywhere():
    ws = _create(_mint(USER_A), "A private")
    b = _bearer(_mint(USER_B))
    assert client.get(f"/api/workspaces/{ws['id']}",
                      headers=b).status_code == 404
    assert client.delete(f"/api/workspaces/{ws['id']}",
                         headers=b).status_code == 404
    upload = client.post(
        f"/api/documents/upload?workspace_id={ws['id']}", headers=b,
        files={"file": ("x.pdf", b"%PDF-1.4 fake", "application/pdf")})
    assert upload.status_code == 404
    ask = client.post("/api/chat/ask", headers=b, json={
        "question": "anything", "workspace_id": ws["id"]})
    assert ask.status_code == 404
    # …and it still exists for its owner afterwards.
    assert client.get(f"/api/workspaces/{ws['id']}",
                      headers=_bearer(_mint(USER_A))).status_code == 200


def test_anonymous_behaviour_is_unchanged_when_accounts_on():
    ws = _create(_mint(USER_A), "A owned")
    # No token at all: everything works exactly as before accounts.
    assert client.get(f"/api/workspaces/{ws['id']}").status_code == 200
    listed = client.get("/api/workspaces").json()
    assert ws["id"] in {w["id"] for w in listed}
    anon_ws = _create(name="Anon workspace")
    assert anon_ws["owner_id"] is None


def test_invalid_and_expired_tokens_are_anonymous_never_errors():
    for token in ("garbage.token.value",
                  _mint(USER_A, expires=timedelta(minutes=-1)),
                  _mint(USER_A, key=OTHER_PEM)):
        r = client.post("/api/workspaces", headers=_bearer(token),
                        json={"name": "Sneaky", "description": ""})
        assert r.status_code == 201, r.text
        assert r.json()["owner_id"] is None


def test_auth_disabled_ignores_authorization_header(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    r = client.post("/api/workspaces",
                    headers={"Authorization": "Bearer whatever"},
                    json={"name": "No accounts", "description": ""})
    assert r.status_code == 201
    assert r.json()["owner_id"] is None
    assert client.get("/api/workspaces").status_code == 200
