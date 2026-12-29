"""Shared extracted-text caps for document ingestion.

Every extractor (PDF, DOCX, PPTX) bounds the TOTAL text it pulls
out of one document, not just the size of each part/page/slide:
a file made of many individually-small parts must not add up to
an unbounded ingest. The cap is the existing
``MAX_EXTRACTED_TEXT_CHARS`` env knob (default 2,000,000
characters) that the Office parser already used, so all formats
share one limit and one place to tune it.

Extractors enforce the cap DURING extraction — as soon as the
running total passes the cap they raise
``ExtractedTextTooLargeError`` instead of finishing the parse and
only then discovering the document is too big. The router maps
that error to a readable 413; other extraction ``ValueError``s
(corrupt or mislabelled files) stay 400.
"""
from __future__ import annotations

import os

DEFAULT_MAX_EXTRACTED_TEXT_CHARS = 2_000_000


class ExtractedTextTooLargeError(ValueError):
    """The document's extracted text (or page/slide count) exceeds
    the configured ingestion cap. The message is safe to show the
    user; the router answers 413."""


def max_extracted_chars() -> int:
    """Total extracted-text cap per document, in characters.

    Env ``MAX_EXTRACTED_TEXT_CHARS``; missing, unparsable or
    non-positive values fall back to the default (a typo must not
    silently disable the cap)."""
    try:
        value = int(os.getenv("MAX_EXTRACTED_TEXT_CHARS")
                    or DEFAULT_MAX_EXTRACTED_TEXT_CHARS)
    except ValueError:
        return DEFAULT_MAX_EXTRACTED_TEXT_CHARS
    return value if value > 0 else DEFAULT_MAX_EXTRACTED_TEXT_CHARS


def too_large_message(what: str = "text") -> str:
    return (f"This document's extracted {what} is larger than the "
            f"{max_extracted_chars():,}-character ingestion limit. "
            "Split it into smaller documents and upload those.")


def check_total_chars(total: int) -> None:
    """Raise when a running extracted-text total passes the cap."""
    if total > max_extracted_chars():
        raise ExtractedTextTooLargeError(too_large_message())
