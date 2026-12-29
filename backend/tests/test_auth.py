"""Supabase accounts and workspace ownership.

The contract under test (services/auth.py + the repositories'
owner_id rules):

- Subjects belong to signed-in users. No SUPABASE_URL, or a
  no/invalid/expired token, means anonymous: anonymous callers
  see NO workspace data, cannot create subjects (401), and
  unowned rows from before accounts are visible to nobody.
  Omitting or invalidating the token must never expose a
  signed-in user's private workspace or its data (the regression
  suite at the bottom of this file pins every endpoint).
- A verified token's ``sub`` stamps workspaces its owner creates
  (never null); lists show only the caller's own workspaces;
  another user's workspace is a 404 to them everywhere (get,
  delete, upload, chat). Nothing is seeded on startup.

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


def test_list_shows_only_own_not_unowned_or_other_users():
    from app.repositories import get_repository
    # An unowned row left over from before accounts: visible to
    # nobody, signed in or not.
    legacy = get_repository().create_workspace("Legacy Row", "old")
    assert legacy["owner_id"] is None
    assert client.get("/api/workspaces").json() == []

    mine = _create(_mint(USER_A), "A only")
    _create(_mint(USER_B), "B only")

    a_list = client.get("/api/workspaces",
                        headers=_bearer(_mint(USER_A))).json()
    assert {w["id"] for w in a_list} == {mine["id"]}
    assert all(w["owner_id"] == USER_A for w in a_list)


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


def test_anonymous_sees_no_workspaces_when_accounts_on():
    ws = _create(_mint(USER_A), "A owned")
    # No token at all: the owned workspace is invisible (404, and
    # absent from the list); the list itself is empty.
    assert client.get(f"/api/workspaces/{ws['id']}").status_code == 404
    assert client.get("/api/workspaces").json() == []
    # Anonymous creation is refused: subjects need a signed-in owner.
    r = client.post("/api/workspaces",
                    json={"name": "Anon workspace", "description": ""})
    assert r.status_code == 401
    assert client.get("/api/workspaces").json() == []


def test_invalid_and_expired_tokens_are_anonymous_never_errors():
    # Reads never error: invalid/expired/forged tokens are simply
    # anonymous, and anonymous sees nothing.
    for token in ("garbage.token.value",
                  _mint(USER_A, expires=timedelta(minutes=-1)),
                  _mint(USER_A, key=OTHER_PEM)):
        r = client.get("/api/workspaces", headers=_bearer(token))
        assert r.status_code == 200, r.text
        assert r.json() == []
        # Writes are refused, and never stamp a null owner.
        r = client.post("/api/workspaces", headers=_bearer(token),
                        json={"name": "Sneaky", "description": ""})
        assert r.status_code == 401, r.text


def test_auth_disabled_ignores_authorization_header(monkeypatch):
    # With no SUPABASE_URL there is no verified user, so the
    # product rule still applies: no workspace data, no creation.
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    r = client.post("/api/workspaces",
                    headers={"Authorization": "Bearer whatever"},
                    json={"name": "No accounts", "description": ""})
    assert r.status_code == 401
    r = client.get("/api/workspaces")
    assert r.status_code == 200
    assert r.json() == []
    health = client.get("/health").json()
    assert health["workspaces"] == 0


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
    assert health["workspaces"] == 0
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


def test_unowned_rows_are_invisible_to_everyone():
    from app.repositories import get_repository
    repo = get_repository()
    legacy = repo.create_workspace("Legacy Row", "pre-accounts")
    assert legacy["owner_id"] is None
    repo.create_document(legacy["id"], "legacy.txt", 1, [
        {"page": 1, "index": 0,
         "text": "Photosynthesis converts sunlight into glucose.",
         "embedding": None}])
    owner = _bearer(_mint(USER_A))

    for headers in ({}, owner):
        assert client.get("/api/workspaces",
                          headers=headers).json() == []
        assert client.get(f"/api/workspaces/{legacy['id']}",
                          headers=headers).status_code == 404
        assert client.get(
            f"/api/documents?workspace_id={legacy['id']}",
            headers=headers).status_code == 404
        assert client.get("/api/documents",
                          headers=headers).json() == []
        ask = client.post("/api/chat/ask", headers=headers, json={
            "question": "photosynthesis sunlight",
            "workspace_id": legacy["id"]})
        assert ask.status_code == 404
        unscoped = client.post("/api/chat/ask", headers=headers, json={
            "question": "photosynthesis sunlight",
            "workspace_id": None})
        assert unscoped.json()["mode"] == "no_match"
        assert "Photosynthesis" not in unscoped.text
        for kind in ("summary", "flashcards"):
            r = client.post(f"/api/generate/{kind}", headers=headers,
                            json={"workspace_id": legacy["id"],
                                  "count": 2})
            assert r.status_code == 404, (kind, r.text)
        assert client.get(
            f"/api/analytics/overview?workspace_id={legacy['id']}",
            headers=headers).status_code == 404
        assert client.get(
            f"/api/export/study-pack?workspace_id={legacy['id']}",
            headers=headers).status_code == 404
        health = client.get("/health", headers=headers).json()
        assert health["workspaces"] == 0
        assert health["documents"] == 0

    # Anonymous writes against the unowned row are refused too.
    upload = client.post(
        f"/api/documents/upload?workspace_id={legacy['id']}",
        files={"file": ("evil.txt", b"evil notes", "text/plain")})
    assert upload.status_code == 404
    assert client.delete(
        f"/api/workspaces/{legacy['id']}").status_code == 404


def test_restart_never_seeds_subjects():
    from app.repositories import get_repository, reset_repository
    # Simulate a backend restart: a fresh repository is empty for
    # anonymous and signed-in callers alike, every time.
    for _ in range(2):
        reset_repository()
        repo = get_repository()
        assert repo.list_workspaces() == []
        assert repo.list_workspaces(owner_id=USER_A) == []
        assert client.get("/api/workspaces").json() == []
        assert client.get(
            "/api/workspaces",
            headers=_bearer(_mint(USER_A))).json() == []


def test_generate_count_is_bounded_and_explicit():
    private = _private_workspace()
    owner = private["owner"]
    ws_id = private["ws"]["id"]
    for bad in (0, 21, -1):
        r = client.post("/api/generate/quiz", headers=owner,
                        json={"workspace_id": ws_id, "count": bad})
        assert r.status_code == 422, (bad, r.text)
    r = client.post("/api/generate/quiz", headers=owner,
                    json={"workspace_id": ws_id, "count": 3})
    assert r.status_code == 200, r.text
    assert len(r.json()["quiz"]) <= 3


def test_postgres_owner_predicate_excludes_anonymous_and_unowned():
    from app.repositories.postgres import PostgresRepository

    assert PostgresRepository._owner_predicate(None) == ("false", ())
    assert PostgresRepository._owner_predicate(None, alias="w") == \
        ("false", ())
    assert PostgresRepository._owner_predicate(USER_A) == \
        ("owner_id = %s", (USER_A,))
    assert PostgresRepository._owner_predicate(USER_A, alias="w") == \
        ("w.owner_id = %s", (USER_A,))
