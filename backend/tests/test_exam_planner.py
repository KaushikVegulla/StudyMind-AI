"""Batch 4, runner-up 5: the light exam-date planner.

The contract under test:

- A workspace carries one optional ``exam_date`` — a plain
  "YYYY-MM-DD" calendar date, None when unset — through both
  repositories (the Postgres round-trip is gated on
  TEST_DATABASE_URL, like the rest of the suite).
- ``PATCH /api/workspaces/{id}`` is the only way to change it: it
  applies just the fields sent, ``exam_date: null`` clears the date,
  and the date is validated strictly (shape AND real calendar date)
  with a 422 otherwise. Gap 5 ownership applies: another user's
  workspace is a 404.
- The analytics overview gains an ``exam`` block only for a scoped
  workspace with a date: whole UTC days left from the pinned clock,
  0 on the day itself, and a past date reported as
  ``status: "passed"`` with ``days_left: null`` — never a negative
  countdown. No date (or the global overview) means ``exam`` is
  None; nothing is inferred.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import os
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository, reset_repository
from app.repositories.memory import MemoryRepository
from app.services import auth
from app.services.analytics import compute_overview

client = TestClient(app)

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)  # a Friday


@pytest.fixture(autouse=True)
def fresh_repo():
    reset_repository()
    yield
    app.dependency_overrides.pop(auth.current_user_id, None)
    reset_repository()


# -- repository round-trip ---------------------------------------------------

def test_memory_repo_exam_date_roundtrip():
    repo = MemoryRepository()
    ws = repo.create_workspace("Planner", "repo test", owner_id=TEST_USER_ID)
    assert ws["exam_date"] is None
    assert repo.get_workspace(ws["id"], owner_id=TEST_USER_ID)["exam_date"] is None

    updated = repo.update_workspace(ws["id"], {"exam_date": "2026-12-12"},
        owner_id=TEST_USER_ID)
    assert updated["exam_date"] == "2026-12-12"
    assert repo.get_workspace(ws["id"],
        owner_id=TEST_USER_ID)["exam_date"] == "2026-12-12"
    assert repo.list_workspaces(owner_id=TEST_USER_ID)[0]["exam_date"] == "2026-12-12"

    # A partial update touches only the fields it carries.
    updated = repo.update_workspace(ws["id"], {"name": "Planner II"},
        owner_id=TEST_USER_ID)
    assert updated["name"] == "Planner II"
    assert updated["exam_date"] == "2026-12-12"

    # Clearing is an explicit None, and sticks.
    updated = repo.update_workspace(ws["id"], {"exam_date": None},
        owner_id=TEST_USER_ID)
    assert updated["exam_date"] is None
    assert repo.get_workspace(ws["id"], owner_id=TEST_USER_ID)["exam_date"] is None

    assert repo.update_workspace("nope", {"exam_date": "2026-12-12"}) is None


def test_memory_repo_create_with_exam_date():
    repo = MemoryRepository()
    ws = repo.create_workspace("Dated", "", exam_date="2027-01-15",
        owner_id=TEST_USER_ID)
    assert ws["exam_date"] == "2027-01-15"


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"),
                    reason="TEST_DATABASE_URL not set - Postgres test skipped")
def test_postgres_repo_exam_date_roundtrip():
    from app.repositories.postgres import PostgresRepository

    repo = PostgresRepository(os.environ["TEST_DATABASE_URL"])
    ws = repo.create_workspace("PgPlanner", "roundtrip", owner_id=TEST_USER_ID)
    try:
        assert ws["exam_date"] is None
        updated = repo.update_workspace(ws["id"],
                                        {"exam_date": "2026-12-12"})
        assert updated["exam_date"] == "2026-12-12"
        assert repo.get_workspace(ws["id"],
            owner_id=TEST_USER_ID)["exam_date"] == "2026-12-12"
        updated = repo.update_workspace(ws["id"], {"exam_date": None},
            owner_id=TEST_USER_ID)
        assert updated["exam_date"] is None
    finally:
        repo.delete_workspace(ws["id"], owner_id=TEST_USER_ID)


# -- PATCH endpoint ------------------------------------------------------------

def _create(name="Patchable"):
    r = client.post("/api/workspaces",
                    json={"name": name, "description": "patch test"})
    assert r.status_code == 201
    return r.json()


def test_patch_sets_and_clears_exam_date():
    ws = _create()
    assert ws["exam_date"] is None

    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"exam_date": "2026-12-12"})
    assert r.status_code == 200
    assert r.json()["exam_date"] == "2026-12-12"

    r = client.get(f"/api/workspaces/{ws['id']}")
    assert r.json()["exam_date"] == "2026-12-12"
    r = client.get("/api/workspaces")
    mine = [w for w in r.json() if w["id"] == ws["id"]]
    assert mine[0]["exam_date"] == "2026-12-12"

    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"exam_date": None})
    assert r.status_code == 200
    assert r.json()["exam_date"] is None


def test_patch_partial_fields_leave_the_rest_alone():
    ws = _create()
    client.patch(f"/api/workspaces/{ws['id']}",
                 json={"exam_date": "2026-12-12"})
    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"name": "Renamed"})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Renamed"
    assert body["description"] == "patch test"
    assert body["exam_date"] == "2026-12-12"


@pytest.mark.parametrize("bad", [
    "2026-02-30",            # not a real calendar date
    "2026-13-01",            # month 13
    "2026-00-10",            # month 0
    "12-12-2026",            # wrong order
    "2026-2-3",              # not zero-padded
    "2026-12-12T00:00:00",   # a datetime, not a date
    "tomorrow",
    "",
])
def test_patch_rejects_invalid_exam_dates(bad):
    ws = _create()
    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"exam_date": bad})
    assert r.status_code == 422
    assert client.get(f"/api/workspaces/{ws['id']}").json()["exam_date"] is None


def test_patch_unknown_workspace_is_404():
    r = client.patch("/api/workspaces/nope",
                     json={"exam_date": "2026-12-12"})
    assert r.status_code == 404


def test_patch_respects_workspace_ownership():
    repo = get_repository()
    ws = repo.create_workspace("Someone Elses", "owned",
                               owner_id=USER_B)

    app.dependency_overrides[auth.current_user_id] = lambda: USER_A
    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"exam_date": "2026-12-12"})
    assert r.status_code == 404

    app.dependency_overrides[auth.current_user_id] = lambda: USER_B
    r = client.patch(f"/api/workspaces/{ws['id']}",
                     json={"exam_date": "2026-12-12"})
    assert r.status_code == 200
    assert r.json()["exam_date"] == "2026-12-12"


# -- analytics exam block ------------------------------------------------------

def _card(due: datetime) -> dict:
    return {"due_at": due.isoformat(), "last_review_at": None}


def _overview(cards, exam_date=None, now=NOW):
    return compute_overview({"workspaces": 1, "documents": 2, "chunks": 9},
                            cards, workspace_id="ws_x", now=now,
                            exam_date=exam_date)


def test_exam_block_counts_whole_days_left():
    cards = [_card(NOW - timedelta(hours=1)), _card(NOW + timedelta(days=5))]
    exam = _overview(cards, exam_date="2026-12-12")["exam"]
    assert exam == {"date": "2026-12-12", "status": "upcoming",
                    "days_left": 8, "due_now": 1, "flashcards_total": 2}


def test_exam_block_today_is_zero_days_left():
    exam = _overview([], exam_date="2026-12-04")["exam"]
    assert exam["status"] == "upcoming"
    assert exam["days_left"] == 0


def test_exam_block_past_date_is_passed_not_negative():
    exam = _overview([], exam_date="2026-12-03")["exam"]
    assert exam["date"] == "2026-12-03"
    assert exam["status"] == "passed"
    assert exam["days_left"] is None


def test_exam_block_absent_without_a_date():
    assert _overview([], exam_date=None)["exam"] is None
    assert _overview([], exam_date="not-a-date")["exam"] is None


def test_exam_block_accepts_a_plain_date_object():
    exam = _overview([], exam_date=date(2026, 12, 12))["exam"]
    assert exam["days_left"] == 8


def test_endpoint_exam_block_scoped_only():
    repo = get_repository()
    ws = repo.create_workspace("Scoped", "endpoint test", owner_id=TEST_USER_ID)
    repo.update_workspace(ws["id"], {"exam_date": "2999-01-01"}, owner_id=TEST_USER_ID)

    r = client.get(f"/api/analytics/overview?workspace_id={ws['id']}")
    assert r.status_code == 200
    exam = r.json()["exam"]
    assert exam["date"] == "2999-01-01"
    assert exam["status"] == "upcoming"
    assert exam["days_left"] > 0
    assert exam["flashcards_total"] == 0

    # The global overview aggregates subjects: no single countdown.
    r = client.get("/api/analytics/overview")
    assert r.status_code == 200
    assert r.json()["exam"] is None

    # A scoped workspace without a date gets no block either.
    plain = repo.create_workspace("Dateless", "endpoint test", owner_id=TEST_USER_ID)
    r = client.get(f"/api/analytics/overview?workspace_id={plain['id']}")
    assert r.json()["exam"] is None
