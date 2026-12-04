"""Downloads: flashcards for Anki + a workspace study pack.

Batch 4, runner-up 2 — generated material was trapped in the app
(StudyFetch exports to Anki/Quizlet; StudyMind could not). Two
read-only downloads, assembled only from what is actually stored:

- ``GET /api/export/flashcards?workspace_id=…[&document_id=…]`` —
  a tab-separated text file Anki imports directly (its documented
  file format: ``#separator:tab`` / ``#html:false`` header comments,
  one card per line, front<TAB>back). Newlines inside card text
  become ``<br>`` — Anki's convention when html is off — and literal
  tabs become spaces so a card can never break the two-column row.
  A workspace with no cards is a 400, the same honest "nothing
  here" the generate routes give, never a header-only file that
  looks like a successful export of nothing.

- ``GET /api/export/study-pack?workspace_id=…`` — one Markdown
  file: the workspace's documents, its stored summary, its
  flashcards as Q/A, its latest stored quiz with answers, and its
  stored mind map as a nested bullet tree.
  Sections for artefacts that do not exist are omitted outright,
  not padded with placeholders. Summaries/quizzes live in the
  generation cache keyed by count, so they are read through
  ``latest_generated`` — the most recently stored payload of each
  kind for the workspace.

Ownership (Gap 5) matches every other router: with a verified
token, another user's workspace is a 404 here too.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from ..repositories import get_repository
from ..services.auth import current_user_id

router = APIRouter(prefix="/export", tags=["export"])


def _visible_workspace(workspace_id: str, user_id: str | None) -> dict:
    workspace = get_repository().get_workspace(workspace_id,
                                               owner_id=user_id)
    if not workspace:
        raise HTTPException(404, "Workspace not found")
    return workspace


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "workspace"


def _download(body: str, filename: str, media_type: str) -> PlainTextResponse:
    return PlainTextResponse(
        body, media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _mind_map_lines(node: dict, depth: int) -> list[str]:
    """A stored mind-map tree as nested Markdown bullets: the title
    at this depth, then each child one level deeper."""
    lines = ["  " * depth + f"- {node['title']}"]
    children = node.get("children")
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict) and child.get("title"):
                lines += _mind_map_lines(child, depth + 1)
    return lines


def _anki_field(text: str) -> str:
    """One TSV field: tabs would break the row, newlines become
    Anki's <br> (the file declares #html:false, where Anki still
    honours <br> as a line break on import)."""
    text = text.replace("\t", " ").replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("\n", "<br>")


@router.get("/flashcards")
def export_flashcards(workspace_id: str,
                      document_id: str | None = None,
                      user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    workspace = _visible_workspace(workspace_id, user_id)
    cards = repo.list_flashcards(workspace_id)
    if document_id:
        if not any(d["id"] == document_id
                   for d in repo.list_documents(workspace_id)):
            raise HTTPException(404, "Document not found in this workspace")
        cards = [c for c in cards if c["document_id"] == document_id]
    if not cards:
        raise HTTPException(
            400, "No flashcards to export in this workspace yet — "
                 "generate some first")
    lines = ["#separator:tab", "#html:false"]
    lines += [f"{_anki_field(c['front'])}\t{_anki_field(c['back'])}"
              for c in cards]
    return _download("\n".join(lines) + "\n",
                     f"studymind-flashcards-{_slug(workspace['name'])}.txt",
                     "text/plain; charset=utf-8")


@router.get("/study-pack")
def export_study_pack(workspace_id: str,
                      user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    workspace = _visible_workspace(workspace_id, user_id)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    parts = [f"# Study pack — {workspace['name']}",
             "",
             f"Exported from StudyMind on {today}. Everything below was "
             "generated from the documents in this workspace."]

    documents = repo.list_documents(workspace_id)
    if documents:
        parts += ["", "## Documents", ""]
        parts += [f"- **{d['filename']}** — {d['pages']} page(s), "
                  f"{d['chunk_count']} chunks (extractor: {d['extractor']})"
                  for d in documents]

    summary = repo.latest_generated(workspace_id, "summary")
    if summary and summary.get("summary"):
        parts += ["", "## Summary", "", summary["summary"]]

    cards = repo.list_flashcards(workspace_id)
    if cards:
        parts += ["", "## Flashcards", ""]
        for i, card in enumerate(cards, 1):
            parts += [f"**Q{i}.** {card['front']}", "",
                      f"**A{i}.** {card['back']}", ""]

    quiz = repo.latest_generated(workspace_id, "quiz")
    items = quiz.get("quiz") if quiz else None
    if items:
        parts += ["## Quiz", ""]
        for i, item in enumerate(items, 1):
            parts.append(f"**{i}. {item['question']}**")
            parts += [f"- {option}" for option in item.get("options", [])]
            parts += [f"- **Answer:** {item['answer']}", ""]

    mind_map = repo.latest_generated(workspace_id, "mind_map")
    tree = mind_map.get("mind_map") if mind_map else None
    if isinstance(tree, dict) and tree.get("title"):
        parts += ["## Mind map", ""]
        parts += _mind_map_lines(tree, 0)

    return _download("\n".join(parts).rstrip() + "\n",
                     f"studymind-study-pack-{_slug(workspace['name'])}.md",
                     "text/markdown; charset=utf-8")
