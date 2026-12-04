"""OCR for photos of notes and scanned PDF pages, via Gemini vision.

Gap 4 (Batch 4): a student photographs a handwritten page, or uploads
a scanned PDF whose pages have no text layer. Until now StudyMind
returned zero chunks for both and said "OCR is not supported yet".
This service reads the image with the vision capability of the same
LLM provider the app already uses (``services/llm.py`` —
Gemini generateContent with an inline image part; Groq only when its
configured model is a vision model).

Honesty rules, enforced here rather than left to callers:

- The transcription prompt demands a faithful transcription and
  forbids completing, correcting or summarising the content.
- No vision provider, a failed call, or a transcription shorter than
  ``MIN_PAGE_TEXT_CHARS`` (the same threshold that marks a page as
  needing OCR) all return None — "no text". OCR output is never
  padded or invented to fill a page.
- OCR is metered, like the commercial tools (Humata and PDF.ai both
  cap OCR pages): at most ``OCR_PAGES_PER_DOCUMENT`` pages per
  document (default 10) are attempted. Pages past the cap are left
  untouched so the caller can report them honestly.

Memory discipline (the Gap 1.2 lesson): pages are OCR'd one at a
time, and a scanned page's embedded image bytes are dropped before
the next page is touched.
"""
from __future__ import annotations

import os

from . import llm
from .pdf_parser import MIN_PAGE_TEXT_CHARS, extract_page_image

EXTRACTOR_NAME = "ocr_gemini"

TRANSCRIPTION_PROMPT = (
    "Transcribe all of the text visible in this image exactly and "
    "faithfully, including handwritten text. Keep the original order "
    "and line breaks. Write mathematical formulas and symbols as "
    "plain text (for example: Z = (X - mu) / sigma, x-bar, sqrt(n)). "
    "Do not add any commentary, explanation or headings of your own. "
    "Do not complete, correct, summarise or rephrase anything: "
    "transcribe only what is actually written, and where a word is "
    "unreadable write [illegible] in its place. Output only the "
    "transcription."
)


def pages_cap() -> int:
    """Maximum OCR attempts per document (env OCR_PAGES_PER_DOCUMENT,
    default 10). Invalid values fall back to the default."""
    try:
        return max(0, int(os.getenv("OCR_PAGES_PER_DOCUMENT") or 10))
    except ValueError:
        return 10


def ocr_available() -> bool:
    """True when a vision-capable provider is configured. When this
    is False the caller keeps the pre-OCR behaviour (the page counts
    as needing OCR and the warning says OCR was not available)."""
    return llm.vision_provider_available()


def transcribe_image(image_bytes: bytes, mime_type: str) -> str | None:
    """Transcribe one image. Returns the text, or None when the
    image could not be read: no provider, provider failure, or a
    result too short to be a real transcription."""
    if not image_bytes:
        return None
    text = llm.generate_vision(TRANSCRIPTION_PROMPT, image_bytes, mime_type)
    if text is None:
        return None
    text = text.strip()
    if len(text) < MIN_PAGE_TEXT_CHARS:
        return None
    return text


def enhance_pdf_pages(pdf_bytes: bytes, pages: list[dict]) -> dict:
    """Try OCR for every page of a PDF that needs it, up to the cap.

    Returns {"pages", "available", "attempted", "ocr_pages",
    "capped_pages"}: the (possibly updated) page list, whether a
    vision provider exists, whether any OCR call was actually made,
    how many pages OCR successfully filled, and how many needy pages
    were skipped purely because of the per-document cap. The input
    list is not mutated.
    """
    new_pages = [dict(p) for p in pages]
    result = {"pages": new_pages, "available": ocr_available(),
              "attempted": False, "ocr_pages": 0, "capped_pages": 0}
    if not result["available"]:
        return result
    cap = pages_cap()
    attempts = 0
    for page in new_pages:
        if len((page.get("text") or "").strip()) >= MIN_PAGE_TEXT_CHARS:
            continue  # real text layer — nothing to OCR
        if attempts >= cap:
            result["capped_pages"] += 1
            continue
        image = extract_page_image(pdf_bytes, page["page"])
        if image is None:
            continue  # no usable embedded image: page stays unread
        attempts += 1
        result["attempted"] = True
        text = transcribe_image(image[0], image[1])
        image = None  # drop this page's bytes before the next page
        if text:
            page["text"] = text
            result["ocr_pages"] += 1
    return result
