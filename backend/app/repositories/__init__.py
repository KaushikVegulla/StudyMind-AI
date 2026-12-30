"""Repository selection.

StudyMind stores its data through one small interface with two backends:

- ``PostgresRepository`` — Supabase Postgres + pgvector, used when
  ``DATABASE_URL`` is set. This is the real persistence layer.
- ``MemoryRepository`` — in-memory, used when no database is configured so
  the app and the tests run anywhere with zero setup.

Routers only ever talk to the interface in ``base.py``, so switching from
local development to Supabase is an environment change, not a code change.
"""
from __future__ import annotations

import os
import threading

from .base import Repository
from .memory import MemoryRepository

_repo: Repository | None = None
_lock = threading.Lock()


def get_repository() -> Repository:
    # Double-checked locking: first calls race across request
    # threads, and building two Postgres pools (one leaked) is
    # exactly the kind of startup race that only shows in prod.
    global _repo
    if _repo is not None:
        return _repo
    with _lock:
        if _repo is not None:
            return _repo
        database_url = os.getenv("DATABASE_URL")
        if database_url:
            from .postgres import PostgresRepository

            _repo = PostgresRepository(database_url)
        else:
            _repo = MemoryRepository()
        return _repo


def reset_repository() -> None:
    """Test helper: drop the cached repository, closing its
    pool so resets do not leak connections/threads."""
    global _repo
    with _lock:
        old, _repo = _repo, None
    if old is not None:
        old.close()
