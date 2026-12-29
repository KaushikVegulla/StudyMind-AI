"""Batch 4 Gap 3: progress analytics + streaks.

The overview is computed from flashcard *current state* only — the
repositories store ``last_review_at`` per card and no review-event
log — so these tests pin exactly that contract: totals, due count,
the 14-day "cards whose latest review fell that day" series, and the
UTC streak rules (today+yesterday = 2, a full-day gap breaks it,
no activity = 0, yesterday-only still counts).
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository, reset_repository
from app.services.analytics import compute_overview

client = TestClient(app)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _card(due: datetime, reviewed: datetime | None = None) -> dict:
    return {"due_at": _iso(due),
            "last_review_at": _iso(reviewed) if reviewed else None}


def _overview(cards, now=NOW):
    return compute_overview({"workspaces": 3, "documents": 8, "chunks": 301},
                            cards, now=now)


def test_totals_due_and_reviewed_counts():
    cards = [
        _card(due=NOW - timedelta(hours=1), reviewed=NOW),          # due, reviewed
        _card(due=NOW + timedelta(days=2), reviewed=NOW),           # not due, reviewed
        _card(due=NOW - timedelta(days=1)),                         # due, never reviewed
        _card(due=NOW + timedelta(days=1)),                         # neither
    ]
    out = _overview(cards)
    assert out["totals"] == {"workspaces": 3, "documents": 8, "chunks": 301}
    assert out["flashcards"] == {"total": 4, "due_now": 2,
                                 "reviewed": 2, "never_reviewed": 2}
    assert out["workspace_id"] is None


def test_activity_series_is_14_days_and_labelled():
    cards = [
        _card(due=NOW, reviewed=NOW),
        _card(due=NOW, reviewed=NOW - timedelta(hours=3)),
        _card(due=NOW, reviewed=NOW - timedelta(days=13)),
        _card(due=NOW, reviewed=NOW - timedelta(days=14)),  # outside window
        _card(due=NOW),                                     # never reviewed
    ]
    out = _overview(cards)
    days = out["activity"]["days"]
    assert len(days) == 14
    assert days[0]["date"] == "2026-11-21"
    assert days[-1] == {"date": "2026-12-04", "cards_reviewed": 2}
    assert days[0]["cards_reviewed"] == 1  # 13 days ago is the first day in
    assert sum(d["cards_reviewed"] for d in days) == 3
    assert out["activity"]["timezone"] == "UTC"
    assert "last_review_at" in out["activity"]["basis"]
    assert out["quiz"]["tracked"] is False


def test_streak_today_and_yesterday_is_two():
    cards = [_card(due=NOW, reviewed=NOW),
             _card(due=NOW, reviewed=NOW - timedelta(days=1)),
             _card(due=NOW, reviewed=NOW - timedelta(days=2))]
    assert _overview(cards)["streak_days"] == 3
    assert _overview(cards[:2])["streak_days"] == 2


def test_streak_gap_breaks_it():
    # Reviewed today and 2 days ago, but not yesterday: streak is 1.
    cards = [_card(due=NOW, reviewed=NOW),
             _card(due=NOW, reviewed=NOW - timedelta(days=2)),
             _card(due=NOW, reviewed=NOW - timedelta(days=3))]
    assert _overview(cards)["streak_days"] == 1


def test_streak_yesterday_only_still_counts():
    cards = [_card(due=NOW, reviewed=NOW - timedelta(days=1)),
             _card(due=NOW, reviewed=NOW - timedelta(days=2))]
    assert _overview(cards)["streak_days"] == 2


def test_streak_no_activity_and_stale_activity_are_zero():
    assert _overview([])["streak_days"] == 0
    assert _overview([_card(due=NOW)])["streak_days"] == 0
    stale = [_card(due=NOW, reviewed=NOW - timedelta(days=2))]
    assert _overview(stale)["streak_days"] == 0


def test_endpoint_overview_shape_and_workspace_scope():
    reset_repository()
    repo = get_repository()
    ws = repo.create_workspace("Analytics Test", "gap3", owner_id=TEST_USER_ID)
    other = repo.create_workspace("Analytics Other", "gap3", owner_id=TEST_USER_ID)
    now = datetime.now(timezone.utc)
    saved = repo.save_flashcards(ws["id"], None,
                                 [{"front": "q1", "back": "a1"},
                                  {"front": "q2", "back": "a2"},
                                  {"front": "q3", "back": "a3"}])
    repo.save_flashcards(other["id"], None, [{"front": "qx", "back": "ax"}])
    # q1 reviewed today and due again now; q2 reviewed yesterday, not
    # due; q3 never reviewed and due (new cards are due immediately).
    repo.update_flashcard_review(saved[0]["id"], {
        "due_at": _iso(now - timedelta(hours=1)),
        "last_review_at": _iso(now)}, owner_id=TEST_USER_ID)
    repo.update_flashcard_review(saved[1]["id"], {
        "due_at": _iso(now + timedelta(days=3)),
        "last_review_at": _iso(now - timedelta(days=1))},
        owner_id=TEST_USER_ID)

    r = client.get(f"/api/analytics/overview?workspace_id={ws['id']}")
    assert r.status_code == 200
    body = r.json()
    assert body["workspace_id"] == ws["id"]
    assert body["totals"]["documents"] == 0
    assert body["totals"]["chunks"] == 0
    assert body["flashcards"] == {"total": 3, "due_now": 2,
                                  "reviewed": 2, "never_reviewed": 1}
    assert body["streak_days"] == 2
    assert len(body["activity"]["days"]) == 14
    assert body["activity"]["days"][-1]["cards_reviewed"] == 1
    assert body["activity"]["days"][-2]["cards_reviewed"] == 1

    r = client.get("/api/analytics/overview")
    assert r.status_code == 200
    assert r.json()["flashcards"]["total"] == 4  # both workspaces

    r = client.get("/api/analytics/overview?workspace_id=nope")
    assert r.status_code == 404
