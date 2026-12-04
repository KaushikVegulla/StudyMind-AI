"""Progress analytics computed from data StudyMind actually stores.

Gap 3 (Batch 4): the app stored flashcard scheduling state but showed
no progress anywhere beyond the due queue. This module turns that
existing state into an honest overview — totals, due count, a 14-day
activity series and a study streak.

What the data can and cannot support (verified against the
repositories and supabase/schema.sql before building this):

- Flashcards store only their *current* state: ``due_at`` and
  ``last_review_at`` (the most recent review, maintained by both
  scheduling engines). There is **no review-event log**, so a card can
  only ever count on the day of its latest review. The activity series
  is therefore "cards whose latest review fell on that day" and is
  labelled exactly that way in the response (``activity.basis``) —
  earlier reviews of the same card are invisible and are never
  reconstructed or guessed.
- Quiz attempts are **not stored anywhere**: quizzes are generated
  (and cached) but answers are never submitted to the backend, so
  there are no scores to summarise. The overview says so
  (``quiz.tracked`` is False) instead of inventing numbers.

All dates are computed in **UTC** — ``last_review_at`` values are
stored as UTC ISO timestamps, and a streak is a run of consecutive
UTC calendar days with at least one card's latest review. A streak
that reached yesterday still counts (today is not over yet); a gap
of a full day or more breaks it.

The exam block (Runner-up 5) is deliberately just as small: a
workspace may carry one ``exam_date`` (a plain calendar date, set
through the workspace PATCH endpoint). When the overview is scoped
to a workspace that has one, ``exam`` reports the date, the whole
UTC days left until it, and the flashcard totals already computed
above — no scheduling, no plan generation. The global (unscoped)
overview aggregates many subjects and has no single exam to count
down to, so ``exam`` is null there; a scoped workspace without a
date also gets null. A past date reports ``status: "passed"`` with
``days_left: null`` rather than a negative countdown.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from .srs import now_utc

ACTIVITY_DAYS = 14

ACTIVITY_BASIS = (
    "Cards whose latest review fell on that day, from each flashcard's "
    "last_review_at (UTC). Individual review events are not logged, so "
    "a card counts only on its most recent review day."
)

QUIZ_NOTE = (
    "Quiz attempts are not recorded — quizzes are generated but answers "
    "are never submitted — so no quiz scores are shown."
)


def _as_utc(value) -> datetime | None:
    """Parse an ISO timestamp (str or datetime) to an aware UTC
    datetime; naive values are assumed to already be UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _exam_block(exam_date, *, today: date, due_now: int,
                flashcards_total: int) -> dict | None:
    """The countdown for one workspace's exam date, or None when no
    usable date is stored. ``exam_date`` arrives as a "YYYY-MM-DD"
    string (both repositories normalise it to that) or a plain
    ``date``; anything unparseable is treated as absent rather than
    guessed at."""
    if exam_date is None:
        return None
    if isinstance(exam_date, datetime):
        exam_day = exam_date.date()
    elif isinstance(exam_date, date):
        exam_day = exam_date
    else:
        try:
            exam_day = date.fromisoformat(str(exam_date))
        except ValueError:
            return None
    days_left = (exam_day - today).days
    block = {"date": exam_day.isoformat(),
             "due_now": due_now,
             "flashcards_total": flashcards_total}
    if days_left < 0:
        block.update({"status": "passed", "days_left": None})
    else:
        block.update({"status": "upcoming", "days_left": days_left})
    return block


def compute_overview(totals: dict, cards: list[dict],
                     workspace_id: str | None = None,
                     now: datetime | None = None,
                     exam_date=None) -> dict:
    """Build the overview payload from repository totals and the full
    flashcard list (each card a repository flashcard dict). ``now`` is
    injectable so tests can pin the clock. ``exam_date`` is the scoped
    workspace's stored exam date (Runner-up 5); callers pass it only
    for a workspace-scoped overview."""
    now = _as_utc(now) or now_utc()
    today = now.date()

    due_now = 0
    reviewed_dates = []
    for card in cards:
        due_at = _as_utc(card.get("due_at"))
        if due_at is not None and due_at <= now:
            due_now += 1
        reviewed_at = _as_utc(card.get("last_review_at"))
        if reviewed_at is not None:
            reviewed_dates.append(reviewed_at.date())

    per_day: dict = {}
    for day in reviewed_dates:
        per_day[day] = per_day.get(day, 0) + 1
    days = []
    for offset in range(ACTIVITY_DAYS - 1, -1, -1):
        day = today - timedelta(days=offset)
        days.append({"date": day.isoformat(),
                     "cards_reviewed": per_day.get(day, 0)})

    active = set(reviewed_dates)
    if today in active:
        anchor = today
    elif today - timedelta(days=1) in active:
        anchor = today - timedelta(days=1)
    else:
        anchor = None
    streak = 0
    while anchor is not None and anchor in active:
        streak += 1
        anchor -= timedelta(days=1)

    return {
        "workspace_id": workspace_id,
        "totals": {"workspaces": int(totals.get("workspaces", 0)),
                   "documents": int(totals.get("documents", 0)),
                   "chunks": int(totals.get("chunks", 0))},
        "flashcards": {"total": len(cards),
                       "due_now": due_now,
                       "reviewed": len(reviewed_dates),
                       "never_reviewed": len(cards) - len(reviewed_dates)},
        "streak_days": streak,
        "activity": {"timezone": "UTC",
                     "basis": ACTIVITY_BASIS,
                     "days": days},
        "quiz": {"tracked": False, "note": QUIZ_NOTE},
        "exam": _exam_block(exam_date, today=today, due_now=due_now,
                            flashcards_total=len(cards)),
    }
