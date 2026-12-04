"""The generated_items kind check in supabase/schema.sql must allow
every kind the code stores — a mismatch only fails on Postgres (the
in-memory repository has no check constraint), which is exactly how
'mind_map' shipped broken in Runner-up 3: every test passed, the
live endpoint 500'd on the insert. This static consistency test
runs anywhere and pins the two sides together."""
import re
from pathlib import Path

SCHEMA = (Path(__file__).resolve().parents[2] / "supabase" / "schema.sql"
          ).read_text(encoding="utf-8")

# Kinds the backend stores via save_generated / reads back.
CODE_KINDS = {"summary", "flashcards", "quiz", "mind_map", "audio_overview"}


def _check_lists(sql: str) -> list[set[str]]:
    return [set(re.findall(r"'([a-z_]+)'", m))
            for m in re.findall(r"check \(kind in \(([^)]*)\)\)", sql)]


def test_schema_has_kind_checks():
    lists = _check_lists(SCHEMA)
    # One in the CREATE TABLE, one in the migration that widens the
    # constraint on pre-existing installs.
    assert len(lists) >= 2, "expected the create-table check and the migration check"


def test_every_kind_check_allows_all_code_kinds():
    for allowed in _check_lists(SCHEMA):
        missing = CODE_KINDS - allowed
        assert not missing, f"schema kind check is missing {missing}"
