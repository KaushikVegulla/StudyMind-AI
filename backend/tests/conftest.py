"""Suite-wide test environment.

Set before any test module imports the app:

- ``EMBEDDINGS_BACKEND=none`` — the suite must never download an
  embedding model; retrieval tests exercise the keyword path or mock
  the embedder (same behaviour CI relies on).
- ``RATE_LIMIT_PER_MINUTE`` — raised far above anything the suite
  sends from its single test client IP, so the production rate
  limiter (default 60/min on chat/generate) cannot trip unrelated
  tests. The limiter itself is tested separately with its own app.

Subjects belong to signed-in users and anonymous callers see no
workspace data, so tests that exercise product behaviour run as a
signed-in user: the ``current_user_id`` dependency is overridden
to ``TEST_USER_ID`` for every test except ``test_auth.py``, which
exercises the real token-verification path (including anonymous
and invalid-token callers) and must not be overridden. Tests that
need a different caller set their own override inside the test;
the fixture restores/clears it afterwards so overrides never leak
between tests.
"""
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

os.environ.setdefault("EMBEDDINGS_BACKEND", "none")
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "100000")

import pytest

# The signed-in user product tests act as. Same id several test
# modules already call USER_A, so their ownership tests (which
# switch the override to USER_A/USER_B) keep their meaning.
TEST_USER_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(autouse=True)
def signed_in_test_user(request):
    if pathlib.Path(str(request.node.fspath)).name == "test_auth.py":
        yield
        return
    from app.main import app
    from app.services.auth import current_user_id

    app.dependency_overrides[current_user_id] = lambda: TEST_USER_ID
    yield
    app.dependency_overrides.pop(current_user_id, None)
