"""No hardcoded or demo subjects in app code.

Subjects come only from the signed-in user's account. This test is
the CI grep: it fails if built-in/demo subject markers reappear in
frontend/src or backend/app. Test fixtures may use subject names as
test data; app code may not.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEARCH_DIRS = [ROOT / "frontend" / "src", ROOT / "backend" / "app"]
PATTERN = re.compile(
    r"FALLBACK|local-(dsa|db|cloud)|seed_if_empty"
    r"|Data Structures with Competitive Coding"
    r"|Relational and Distributed Databases"
    r"|Cloud Practitioner AWS notes"
)


def test_no_hardcoded_or_demo_subject_markers_in_app_code():
    hits = []
    for base in SEARCH_DIRS:
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in {
                ".py", ".js", ".jsx", ".css", ".html", ".json",
            }:
                for lineno, line in enumerate(
                    path.read_text(errors="ignore").splitlines(), 1
                ):
                    if PATTERN.search(line):
                        hits.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert hits == [], "Hardcoded/demo subject markers found:\n" + "\n".join(hits)
