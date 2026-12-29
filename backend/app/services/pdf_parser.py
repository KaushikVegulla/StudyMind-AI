"""Extract text from a PDF, page by page, so citations can name the page.

Extractor interface: one function, two implementations.

- **pypdf** (default) — pure-Python, always installed, extracts the
  text layer page by page.
- **docling** (optional) — when the docling package is importable it
  is used instead: it understands tables and reading order, which
  plain text extraction mangles. It is deliberately NOT in
  requirements.txt: it pulls torch-scale dependencies that do not
  fit the free tier. If docling is present but fails on a file, the
  code falls back to pypdf and the document records the extractor
  that actually ran (``extract_document`` returns its name).

Scanned pages: a page whose extracted text is shorter than
``MIN_PAGE_TEXT_CHARS`` almost certainly holds a scanned image, not
text. Such pages are counted (``pages_needing_ocr``) and reported
honestly on the document. ``services/ocr.py`` tries to read them via
the page's embedded image (``extract_page_image`` below); a page
whose image cannot be extracted, or whose OCR fails, stays counted
and contributes no chunks — its text is never invented.

Bounds, so a hostile or broken file cannot blow up ingestion (the
same caps the Office parser enforces, see ``services/text_caps.py``):

- page count: more than ``MAX_PDF_PAGES`` pages (default 2,000)
  is refused from the page tree BEFORE any text is extracted — a
  tiny file can declare a huge number of blank pages;
- total extracted text: the running total across pages is checked
  as each page lands against ``MAX_EXTRACTED_TEXT_CHARS``
  (default 2,000,000); passing it raises
  ``ExtractedTextTooLargeError`` (router: 413) immediately,
  without extracting the remaining pages.
"""
from __future__ import annotations

import io
import os

from .text_caps import ExtractedTextTooLargeError, check_total_chars

MIN_PAGE_TEXT_CHARS = 20

DEFAULT_EXTRACTOR = "pypdf"


def max_pdf_pages() -> int:
    """Page-count cap per PDF (env ``MAX_PDF_PAGES``, default
    2,000). Missing/unparsable/non-positive values fall back to
    the default so a typo cannot disable the cap."""
    try:
        value = int(os.getenv("MAX_PDF_PAGES") or 2_000)
    except ValueError:
        return 2_000
    return value if value > 0 else 2_000


def _check_page_count(count: int) -> None:
    if count > max_pdf_pages():
        raise ExtractedTextTooLargeError(
            f"This PDF has more than {max_pdf_pages():,} pages, "
            "over the ingestion limit. Split it into smaller "
            "documents and upload those.")


def check_pages_within_caps(pages: list[dict]) -> None:
    """Enforce the page/text caps on an already-extracted page
    list (the docling path, and pages after OCR has filled some
    in). Raises ``ExtractedTextTooLargeError`` over either cap."""
    _check_page_count(len(pages))
    check_total_chars(sum(len(p.get("text") or "") for p in pages))


def docling_available() -> bool:
    try:
        import docling  # noqa: F401
        return True
    except ImportError:
        return False


def _extract_with_pypdf(pdf_bytes: bytes) -> list[dict]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("pypdf is not installed - see backend/requirements.txt") from exc
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise ValueError("Could not read this file as a PDF") from exc
    # Refuse absurd page counts before extracting a single page.
    _check_page_count(len(reader.pages))
    pages = []
    total_chars = 0
    for i, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        total_chars += len(text)
        # Abort as soon as the document total passes the cap;
        # remaining pages are never extracted.
        check_total_chars(total_chars)
        pages.append({"page": i, "text": text})
    return pages


def _extract_with_docling(pdf_bytes: bytes) -> list[dict]:
    """Docling extraction. Only called when docling is importable.

    Docling works on streams; per-page text comes from the converted
    document's page items when the installed version exposes them,
    otherwise the whole-document text is returned as a single page —
    a deliberate simplification, since this path is an optional
    upgrade and never the one the free-tier deployment runs.
    """
    from docling.datamodel.base_models import DocumentStream
    from docling.document_converter import DocumentConverter

    stream = DocumentStream(name="upload.pdf", stream=io.BytesIO(pdf_bytes))
    result = DocumentConverter().convert(stream)
    document = result.document
    pages: list[dict] = []
    page_items = getattr(document, "pages", None)
    if page_items:
        for page_no in sorted(page_items):
            item = page_items[page_no]
            export = getattr(item, "export_to_text", None)
            text = export() if callable(export) else ""
            pages.append({"page": int(page_no), "text": text or ""})
    if not pages:
        pages = [{"page": 1, "text": document.export_to_text() or ""}]
    return pages


def extract_document(pdf_bytes: bytes) -> dict:
    """Return {"pages": [{"page", "text"}, ...], "extractor": name}.

    The extractor that actually ran is named: "docling" only when
    docling was importable AND succeeded, otherwise "pypdf".
    Raises ValueError on bad PDFs (from whichever extractor ran
    last) and ExtractedTextTooLargeError when the page-count or
    total-text cap is exceeded.
    """
    if docling_available():
        try:
            pages = _extract_with_docling(pdf_bytes)
        except Exception:
            pages = None  # fall through to the default extractor
        if pages is not None:
            # Caps apply to whichever extractor ran. Checked
            # outside the fallback above: an over-cap document is
            # refused, not re-extracted with pypdf.
            check_pages_within_caps(pages)
            return {"pages": pages, "extractor": "docling"}
    return {"pages": _extract_with_pypdf(pdf_bytes),
            "extractor": DEFAULT_EXTRACTOR}


def extract_pages(pdf_bytes: bytes) -> list[dict]:
    """Return [{"page": 1, "text": "..."}, ...]. Raises ValueError on bad PDFs."""
    return extract_document(pdf_bytes)["pages"]


def count_pages_needing_ocr(pages: list[dict]) -> int:
    """Pages with almost no extracted text: scanned images, most
    likely. They contribute nothing until OCR reads them."""
    return sum(1 for p in pages
               if len((p.get("text") or "").strip()) < MIN_PAGE_TEXT_CHARS)


def _image_mime(data: bytes) -> str | None:
    """Sniff an extracted image's type from its magic bytes. Only
    JPEG and PNG are returned: those are what the vision provider
    accepts and what the photo-upload path validates."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def extract_page_image(pdf_bytes: bytes,
                       page_number: int) -> tuple[bytes, str] | None:
    """Return ``(image_bytes, mime_type)`` for the largest embedded
    image on one page, or None when the page has no usable image.

    Used to OCR scanned pages: a scanned page is (almost always) one
    big embedded image. The PDF is re-opened per page on purpose —
    OCR is capped per document, and this keeps only the current
    page's image in memory instead of decoding every page at once.
    Images whose bytes are not JPEG/PNG are skipped: the vision
    provider cannot take them, and converting them would need an
    imaging library the free tier deliberately does not carry.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("pypdf is not installed - see backend/requirements.txt") from exc
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        page = reader.pages[page_number - 1]
        images = list(page.images)
    except Exception:
        return None
    best: tuple[bytes, str] | None = None
    for image in images:
        try:
            data = image.data
        except Exception:
            continue
        if not data:
            continue
        mime = _image_mime(data)
        if mime is None:
            continue
        if best is None or len(data) > len(best[0]):
            best = (data, mime)
    return best
