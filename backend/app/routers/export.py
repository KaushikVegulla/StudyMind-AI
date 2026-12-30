"""Downloads: flashcards for Anki, a workspace study pack, audio.

Batch 4, runner-up 2 — generated material was trapped in the app
(StudyFetch exports to Anki/Quizlet; StudyMind could not). Read-only
downloads, assembled only from what is actually stored:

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

Ownership matches every other router: another user's workspace
is a 404 here too, and for anonymous callers every workspace is.

Batch 4, runner-up 4 adds a third download:

- ``GET /api/export/audio-overview?workspace_id=…[&document_id=…]``
  — the stored narration script (``POST /api/generate/audio-overview``)
  synthesised to a WAV file by Gemini TTS, on demand. The script is
  the stored artefact; audio is never stored. No script yet is the
  same honest 400 as an empty flashcard deck, and a TTS failure is
  a 503 saying the AI voice is unavailable — never a silent file.
"""
from __future__ import annotations

import io
import re
import wave
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response

from ..repositories import get_repository
from ..services import llm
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
    cards = repo.list_flashcards(workspace_id, owner_id=user_id)
    if document_id:
        if not any(d["id"] == document_id
                   for d in repo.list_documents(workspace_id, owner_id=user_id)):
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

    # Ready-only: a processing/failed document contributed nothing
    # to the pack, so listing it would claim material that is not
    # actually in here.
    documents = [d for d in repo.list_documents(workspace_id,
                                                owner_id=user_id)
                 if d.get("status", "ready") == "ready"]
    if documents:
        parts += ["", "## Documents", ""]
        parts += [f"- **{d['filename']}** — {d['pages']} page(s), "
                  f"{d['chunk_count']} chunks (extractor: {d['extractor']})"
                  for d in documents]

    summary = repo.latest_generated(workspace_id, "summary",
                                    owner_id=user_id)
    if summary and summary.get("summary"):
        parts += ["", "## Summary", "", summary["summary"]]

    cards = repo.list_flashcards(workspace_id, owner_id=user_id)
    if cards:
        parts += ["", "## Flashcards", ""]
        for i, card in enumerate(cards, 1):
            parts += [f"**Q{i}.** {card['front']}", "",
                      f"**A{i}.** {card['back']}", ""]

    quiz = repo.latest_generated(workspace_id, "quiz", owner_id=user_id)
    items = quiz.get("quiz") if quiz else None
    if items:
        parts += ["## Quiz", ""]
        for i, item in enumerate(items, 1):
            parts.append(f"**{i}. {item['question']}**")
            parts += [f"- {option}" for option in item.get("options", [])]
            parts += [f"- **Answer:** {item['answer']}", ""]

    mind_map = repo.latest_generated(workspace_id, "mind_map",
                                     owner_id=user_id)
    tree = mind_map.get("mind_map") if mind_map else None
    if isinstance(tree, dict) and tree.get("title"):
        parts += ["## Mind map", ""]
        parts += _mind_map_lines(tree, 0)

    return _download("\n".join(parts).rstrip() + "\n",
                     f"studymind-study-pack-{_slug(workspace['name'])}.md",
                     "text/markdown; charset=utf-8")


@router.get("/audio-overview")
def export_audio_overview(workspace_id: str,
                          document_id: str | None = None,
                          count: int = Query(default=5, ge=1, le=20),
                          user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    workspace = _visible_workspace(workspace_id, user_id)
    if document_id and not any(d["id"] == document_id
                                for d in repo.list_documents(workspace_id, owner_id=user_id)):
        raise HTTPException(404, "Document not found in this workspace")
    # The generate route caches by the count the user chose; the
    # caller passes that count here. A script stored under any
    # other count is found via latest_generated — accepted only
    # when its recorded scope matches this request exactly.
    stored = repo.get_generated(workspace_id, document_id,
                                "audio_overview", count, owner_id=user_id)
    if stored is None:
        latest = repo.latest_generated(workspace_id, "audio_overview",
                                       owner_id=user_id)
        if latest and latest.get("document_id") == document_id:
            stored = latest
    script = (stored or {}).get("script")
    if not script:
        raise HTTPException(
            400, "No audio overview script for this material yet — "
                 "generate the audio overview first, then download "
                 "the audio")
    speech = llm.generate_speech(script)
    if speech is None:
        raise HTTPException(
            503, "The AI voice is unavailable right now (Gemini TTS "
                 "did not respond). The narration script can still "
                 "be read aloud by your browser — use Listen in the "
                 "app instead of this download")
    pcm, rate = speech
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)      # Gemini TTS returns mono PCM16
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return Response(
        buffer.getvalue(), media_type="audio/wav",
        headers={"Content-Disposition":
                 f'attachment; filename="studymind-audio-overview-'
                 f'{_slug(workspace["name"])}.wav"'})
