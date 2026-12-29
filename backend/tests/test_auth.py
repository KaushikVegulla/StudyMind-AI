"""Batch 4 Gap 5: optional Supabase accounts.

The contract under test (services/auth.py + the repositories'
owner_id rules):

- No SUPABASE_URL (the default) or no/invalid/expired token means
  anonymous — never an error, but anonymous access is scoped to
  legacy unowned (seeded/demo) workspaces ONLY. Omitting or
  invalidating the token must never expose a signed-in user's
  private workspace or its data (the auth-bypass regression suite
  at the bottom of this file pins every endpoint).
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


SECRET_TEXT = (
    b"Zorblaxian quantum ledger reconciles every private study "
    b"transaction exactly. Zorblaxian quantum ledger seals each "
    b"private revision block with a unique checksum. Students verify "
    b"Zorblaxian quantum ledger entries before every private "
    b"examination session.")


def _upload(headers: dict, workspace_id: str,
            filename: str = "private-notes.txt",
            text: bytes = SECRET_TEXT) -> dict:
    r = client.post(f"/api/documents/upload?workspace_id={workspace_id}",
                    headers=headers,
                    files={"file": (filename, text, "text/plain")})
    assert r.status_code == 201, r.text
    return r.json()


def _private_workspace() -> dict:
    """User A's workspace with one document and generated flashcards."""
    owner = _bearer(_mint(USER_A))
    ws = _create(_mint(USER_A), "A private")
    doc = _upload(owner, ws["id"])
    r = client.post("/api/generate/flashcards", headers=owner,
                    json={"workspace_id": ws["id"], "count": 2})
    assert r.status_code == 200, r.text
    cards = r.json()["flashcards"]
    assert cards
    return {"ws": ws, "doc": doc, "cards": cards, "owner": owner}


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


def test_anonymous_sees_only_unowned_workspaces_when_accounts_on():
    ws = _create(_mint(USER_A), "A owned")
    # No token at all: the owned workspace is invisible (404, and
    # absent from the list); only unowned workspaces are exposed.
    assert client.get(f"/api/workspaces/{ws['id']}").status_code == 404
    listed = client.get("/api/workspaces").json()
    assert ws["id"] not in {w["id"] for w in listed}
    assert all(w["owner_id"] is None for w in listed)
    # Anonymous creation still works and stamps no owner.
    anon_ws = _create(name="Anon workspace")
    assert anon_ws["owner_id"] is None
    assert client.get(f"/api/workspaces/{anon_ws['id']}").status_code == 200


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


# -- auth-bypass regression suite -----------------------------------------
# Omitting the token, sending an invalid one, or signing in as
# another user must never expose User A's private workspace or any
# data derived from it, on any endpoint, scoped or unscoped.

INTRUDERS = [
    pytest.param({}, id="anonymous"),
    pytest.param({"Authorization": "Bearer garbage.token.value"},
                 id="invalid_token"),
    pytest.param(_bearer(_mint(USER_B)), id="other_user"),
]


@pytest.mark.parametrize("headers", INTRUDERS)
def test_private_workspace_and_data_isolated_from_non_owners(headers):
    private = _private_workspace()
    ws_id = private["ws"]["id"]
    doc_id = private["doc"]["id"]
    card_id = private["cards"][0]["id"]

    # Workspaces: list / get / patch / delete.
    listed = client.get("/api/workspaces", headers=headers).json()
    assert ws_id not in {w["id"] for w in listed}
    assert client.get(f"/api/workspaces/{ws_id}",
                      headers=headers).status_code == 404
    assert client.patch(f"/api/workspaces/{ws_id}", headers=headers,
                        json={"name": "Hijacked"}).status_code == 404
    assert client.delete(f"/api/workspaces/{ws_id}",
                         headers=headers).status_code == 404

    # Documents: scoped list 404s, unscoped list hides it, upload
    # and delete are refused.
    assert client.get(f"/api/documents?workspace_id={ws_id}",
                      headers=headers).status_code == 404
    unscoped_docs = client.get("/api/documents", headers=headers).json()
    assert doc_id not in {d["id"] for d in unscoped_docs}
    assert "private-notes.txt" not in {d["filename"]
                                       for d in unscoped_docs}
    upload = client.post(f"/api/documents/upload?workspace_id={ws_id}",
                         headers=headers,
                         files={"file": ("evil.txt", b"evil notes here",
                                         "text/plain")})
    assert upload.status_code == 404
    assert client.delete(f"/api/documents/{doc_id}",
                         headers=headers).status_code == 404

    # Chat: scoped 404s; unscoped must not retrieve private chunks.
    ask = client.post("/api/chat/ask", headers=headers, json={
        "question": "Zorblaxian quantum ledger", "workspace_id": ws_id})
    assert ask.status_code == 404
    unscoped_ask = client.post("/api/chat/ask", headers=headers, json={
        "question": "Zorblaxian quantum ledger", "workspace_id": None})
    assert unscoped_ask.status_code == 200
    assert unscoped_ask.json()["mode"] == "no_match"
    assert unscoped_ask.json()["citations"] == []
    assert "Zorblaxian" not in unscoped_ask.text

    # Flashcards: list/due scoped 404, unscoped empty, review and
    # delete refused.
    assert client.get(f"/api/generate/flashcards?workspace_id={ws_id}",
                      headers=headers).status_code == 404
    assert client.get("/api/generate/flashcards",
                      headers=headers).json()["flashcards"] == []
    assert client.get(
        f"/api/generate/flashcards/due?workspace_id={ws_id}",
        headers=headers).status_code == 404
    assert client.get("/api/generate/flashcards/due",
                      headers=headers).json()["flashcards"] == []
    assert client.post("/api/generate/flashcards/review",
                       headers=headers,
                       json={"flashcard_id": card_id,
                             "grade": 5}).status_code == 404
    assert client.delete(f"/api/generate/flashcards/{card_id}",
                         headers=headers).status_code == 404

    # Generation endpoints all 404 on the private workspace.
    for kind in ("summary", "flashcards", "quiz", "mind-map",
                 "audio-overview"):
        r = client.post(f"/api/generate/{kind}", headers=headers,
                        json={"workspace_id": ws_id, "count": 2})
        assert r.status_code == 404, (kind, r.text)
        assert "Zorblaxian" not in r.text

    # Exports all 404.
    for path in (f"/api/export/flashcards?workspace_id={ws_id}",
                 f"/api/export/study-pack?workspace_id={ws_id}",
                 f"/api/export/audio-overview?workspace_id={ws_id}"):
        r = client.get(path, headers=headers)
        assert r.status_code == 404, (path, r.text)
        assert "Zorblaxian" not in r.text

    # Analytics: scoped 404s; unscoped totals exclude private data.
    assert client.get(f"/api/analytics/overview?workspace_id={ws_id}",
                      headers=headers).status_code == 404
    overview = client.get("/api/analytics/overview",
                          headers=headers).json()
    assert overview["totals"]["documents"] == 0
    assert overview["totals"]["chunks"] == 0
    assert overview["flashcards"]["total"] == 0
    health = client.get("/health", headers=headers).json()
    assert health["documents"] == 0
    assert health["chunks"] == 0

    # Nothing was modified: the owner still sees everything.
    owner = private["owner"]
    assert client.get(f"/api/workspaces/{ws_id}",
                      headers=owner).status_code == 200
    docs = client.get(f"/api/documents?workspace_id={ws_id}",
                      headers=owner).json()
    assert [d["id"] for d in docs] == [doc_id]
    cards = client.get(f"/api/generate/flashcards?workspace_id={ws_id}",
                       headers=owner).json()["flashcards"]
    assert card_id in {c["id"] for c in cards}


def test_owner_retains_full_access_to_own_workspace_and_data():
    private = _private_workspace()
    owner = private["owner"]
    ws_id = private["ws"]["id"]
    doc_id = private["doc"]["id"]
    card_id = private["cards"][0]["id"]

    assert client.get(f"/api/workspaces/{ws_id}",
                      headers=owner).status_code == 200
    renamed = client.patch(f"/api/workspaces/{ws_id}", headers=owner,
                           json={"name": "A private renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "A private renamed"
    assert ws_id in {w["id"] for w in
                     client.get("/api/workspaces", headers=owner).json()}

    scoped_docs = client.get(f"/api/documents?workspace_id={ws_id}",
                             headers=owner).json()
    assert [d["id"] for d in scoped_docs] == [doc_id]
    assert doc_id in {d["id"] for d in
                      client.get("/api/documents", headers=owner).json()}

    for payload in ({"question": "Zorblaxian quantum ledger",
                     "workspace_id": ws_id},
                    {"question": "Zorblaxian quantum ledger",
                     "workspace_id": None}):
        ask = client.post("/api/chat/ask", headers=owner, json=payload)
        assert ask.status_code == 200, ask.text
        assert ask.json()["citations"]
        assert ask.json()["citations"][0]["document"] == \
            "private-notes.txt"

    for path in (f"/api/generate/flashcards?workspace_id={ws_id}",
                 "/api/generate/flashcards",
                 f"/api/generate/flashcards/due?workspace_id={ws_id}",
                 "/api/generate/flashcards/due"):
        cards = client.get(path, headers=owner).json()["flashcards"]
        assert card_id in {c["id"] for c in cards}, path
    review = client.post("/api/generate/flashcards/review",
                         headers=owner,
                         json={"flashcard_id": card_id, "grade": 4})
    assert review.status_code == 200, review.text

    for kind in ("summary", "quiz", "mind-map", "audio-overview"):
        r = client.post(f"/api/generate/{kind}", headers=owner,
                        json={"workspace_id": ws_id, "count": 2})
        assert r.status_code == 200, (kind, r.text)

    exported = client.get(f"/api/export/flashcards?workspace_id={ws_id}",
                          headers=owner)
    assert exported.status_code == 200
    assert "Zorblaxian" in exported.text
    pack = client.get(f"/api/export/study-pack?workspace_id={ws_id}",
                      headers=owner)
    assert pack.status_code == 200
    assert "private-notes.txt" in pack.text

    scoped = client.get(f"/api/analytics/overview?workspace_id={ws_id}",
                        headers=owner).json()
    assert scoped["totals"]["documents"] == 1
    unscoped = client.get("/api/analytics/overview",
                          headers=owner).json()
    assert unscoped["totals"]["documents"] == 1
    assert unscoped["flashcards"]["total"] >= 1
    assert client.get("/health", headers=owner).json()["documents"] == 1

    assert client.delete(f"/api/generate/flashcards/{card_id}",
                         headers=owner).status_code == 204
    assert client.delete(f"/api/documents/{doc_id}",
                         headers=owner).status_code == 204
    assert client.delete(f"/api/workspaces/{ws_id}",
                         headers=owner).status_code == 204
    assert client.get(f"/api/workspaces/{ws_id}",
                      headers=owner).status_code == 404


def test_anonymous_still_accesses_unowned_seeded_workspaces():
    private = _private_workspace()
    seeded = client.get("/api/workspaces").json()
    assert seeded and all(w["owner_id"] is None for w in seeded)
    assert private["ws"]["id"] not in {w["id"] for w in seeded}
    seeded_id = seeded[0]["id"]

    assert client.get(f"/api/workspaces/{seeded_id}").status_code == 200
    doc = _upload({}, seeded_id, filename="public-notes.txt",
                  text=(b"Photosynthesis converts sunlight water and "
                        b"carbon dioxide into oxygen and glucose energy. "
                        b"Chlorophyll in leaves captures the sunlight "
                        b"that drives photosynthesis in green plants."))
    docs = client.get(f"/api/documents?workspace_id={seeded_id}").json()
    assert doc["id"] in {d["id"] for d in docs}
    ask = client.post("/api/chat/ask", json={
        "question": "photosynthesis sunlight chlorophyll",
        "workspace_id": seeded_id})
    assert ask.status_code == 200
    assert ask.json()["citations"]
    for kind in ("summary", "flashcards"):
        r = client.post(f"/api/generate/{kind}",
                        json={"workspace_id": seeded_id, "count": 2})
        assert r.status_code == 200, (kind, r.text)
    overview = client.get(
        f"/api/analytics/overview?workspace_id={seeded_id}")
    assert overview.status_code == 200
    # …while the private workspace stays invisible throughout.
    assert client.get(
        f"/api/workspaces/{private['ws']['id']}").status_code == 404


def test_postgres_owner_predicate_restricts_anonymous_to_unowned():
    from app.repositories.postgres import PostgresRepository

    assert PostgresRepository._owner_predicate(None) == \
        ("owner_id is null", ())
    assert PostgresRepository._owner_predicate(None, alias="w") == \
        ("w.owner_id is null", ())
    assert PostgresRepository._owner_predicate(USER_A) == \
        ("(owner_id is null or owner_id = %s)", (USER_A,))
    assert PostgresRepository._owner_predicate(USER_A, alias="w") == \
        ("(w.owner_id is null or w.owner_id = %s)", (USER_A,))
