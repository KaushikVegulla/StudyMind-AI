"""Extract text from Office documents (DOCX/PPTX) and plain-text
files (TXT/MD), page by page, so citations can name the page — the
same ``{"pages": [{"page", "text"}], "extractor": name}`` shape
``pdf_parser.extract_document`` returns.

Standard library only (``zipfile`` + ``xml.etree``): DOCX and PPTX
are ZIP containers of XML parts, and the text lives in a handful of
well-known parts — ``word/document.xml`` for DOCX, one
``ppt/slides/slideN.xml`` per slide for PPTX. No python-docx /
python-pptx dependency is needed for plain text extraction, and none
is added.

Validation is by content, not by the file name: an Office upload
must carry the ZIP signature, a ``[Content_Types].xml`` part, and
the part that defines the format (``word/document.xml`` /
``ppt/presentation.xml``). Anything else raises ``ValueError`` and
the router answers 400, exactly like a mislabelled PDF.

Page model: a DOCX or a text file is one page (page 1) — Word has no
fixed pages without rendering. A PPTX gets one page per slide, in
slide-number order, so a citation can say "slide 3" through the
existing page field.

Bounds, so a hostile or broken file cannot blow up ingestion:

- each ZIP part is size-checked from the central directory
  (``ZipInfo.file_size``) BEFORE it is read; a part larger than
  ``MAX_ZIP_ENTRY_BYTES`` (default 20 MB) is refused;
- the TOTAL extracted text of one DOCX/PPTX is capped at
  ``MAX_EXTRACTED_TEXT_CHARS`` (default 2,000,000 characters, see
  ``services/text_caps.py``), enforced DURING extraction: the
  running total is checked as each paragraph/slide lands and
  ``ExtractedTextTooLargeError`` (router: 413) is raised as soon
  as it passes the cap, so a deck of many individually-small
  slides is refused without parsing the rest of it;
- a PPTX is additionally bounded in slide count
  (``MAX_PPTX_SLIDES``, default 2,000) and in the cumulative
  uncompressed size of the slide parts actually read
  (``MAX_OFFICE_TOTAL_BYTES``, default 100 MB), so thousands of
  empty or text-less slides cannot burn unbounded CPU either;
- plain-text files keep the older behaviour: text past the same
  cap is dropped and the result is flagged ``truncated`` so the
  router can warn honestly instead of silently losing content.

An empty or text-less file is not an error: it yields pages with
empty text, the ingest pipeline produces zero chunks, and the
router's no-readable-text warning fires — text is never invented.
"""
from __future__ import annotations

import io
import os
import re
import zipfile
import xml.etree.ElementTree as ET

from .text_caps import (ExtractedTextTooLargeError, check_total_chars,
                        max_extracted_chars)

ZIP_MAGIC = b"PK\x03\x04"

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_W_P = f"{{{_W_NS}}}p"
_W_TBL = f"{{{_W_NS}}}tbl"
_W_TR = f"{{{_W_NS}}}tr"
_W_TC = f"{{{_W_NS}}}tc"
_W_T = f"{{{_W_NS}}}t"
_W_TAB = f"{{{_W_NS}}}tab"
_A_P = f"{{{_A_NS}}}p"
_A_T = f"{{{_A_NS}}}t"

_SLIDE_PART = re.compile(r"ppt/slides/slide(\d+)\.xml$")


def _max_extracted_chars() -> int:
    return max_extracted_chars()


def _max_entry_bytes() -> int:
    try:
        return int(os.getenv("MAX_ZIP_ENTRY_BYTES") or 20_000_000)
    except ValueError:
        return 20_000_000


def _env_cap(name: str, default: int) -> int:
    """A positive env-tunable cap; missing/unparsable/non-positive
    values fall back to the default so a typo cannot disable it."""
    try:
        value = int(os.getenv(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _max_pptx_slides() -> int:
    return _env_cap("MAX_PPTX_SLIDES", 2_000)


def _max_office_total_bytes() -> int:
    return _env_cap("MAX_OFFICE_TOTAL_BYTES", 100_000_000)


def _cap(pages: list[dict]) -> tuple[list[dict], bool]:
    """Truncate plain-text pages to the extracted-text cap.

    Only the TXT/MD path truncates (with the ``truncated`` flag
    driving the router's warning); DOCX/PPTX/PDF refuse over-cap
    documents with ``ExtractedTextTooLargeError`` instead.
    """
    cap = _max_extracted_chars()
    total = 0
    truncated = False
    for page in pages:
        text = page["text"]
        if total + len(text) <= cap:
            total += len(text)
            continue
        page["text"] = text[:max(0, cap - total)]
        total = cap
        truncated = True
    return pages, truncated


def decode_text(data: bytes) -> str:
    """Decode a plain-text upload: UTF-8 first, latin-1 fallback
    (latin-1 decodes any byte sequence, so this never fails)."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_HEADING = re.compile(r"^#{1,6}\s+", re.MULTILINE)
_MD_BOLD = re.compile(r"(\*\*|__)(.+?)\1")
_MD_ITALIC = re.compile(r"\*([^*\n]+)\*")
_MD_CODE = re.compile(r"`([^`\n]+)`")


def clean_markdown(text: str) -> str:
    """Light Markdown cleanup so the stored text reads as prose:
    heading markers, emphasis, code ticks and link/image syntax are
    unwrapped to their visible text. Nothing is added, reordered or
    summarised — the words stay exactly the author's."""
    text = _MD_IMAGE.sub(r"\1", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_HEADING.sub("", text)
    text = _MD_BOLD.sub(r"\2", text)
    text = _MD_ITALIC.sub(r"\1", text)
    text = _MD_CODE.sub(r"\1", text)
    return text


def extract_text_file(data: bytes, markdown: bool = False) -> dict:
    """A .txt / .md upload: the whole file as a single page."""
    text = decode_text(data)
    if markdown:
        text = clean_markdown(text)
    pages, truncated = _cap([{"page": 1, "text": text.strip()}])
    return {"pages": pages,
            "extractor": "markdown" if markdown else "text",
            "truncated": truncated}


def _open_office_zip(data: bytes, label: str) -> zipfile.ZipFile:
    if not data.startswith(ZIP_MAGIC):
        raise ValueError(f"This file does not look like a {label} "
                         "document (not a ZIP/Office container)")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Could not read this file as a {label} "
                         "document") from exc
    if "[Content_Types].xml" not in archive.namelist():
        archive.close()
        raise ValueError(f"This file does not look like a {label} "
                         "document (missing [Content_Types].xml)")
    return archive


def _read_part(archive: zipfile.ZipFile, name: str, label: str,
               info: zipfile.ZipInfo | None = None) -> bytes:
    """Read one ZIP part, refusing absurd uncompressed sizes before
    a single byte is decompressed."""
    if info is None:
        info = archive.getinfo(name)
    if info.file_size > _max_entry_bytes():
        raise ValueError(
            f"This {label} document has an implausibly large part "
            f"({name}: {info.file_size} bytes uncompressed) and was "
            "refused")
    return archive.read(name)


def _parse_xml(raw: bytes, label: str) -> ET.Element:
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Could not parse this {label} document's "
                         "XML content") from exc


def _docx_paragraph_text(paragraph: ET.Element) -> str:
    parts = []
    for node in paragraph.iter():
        if node.tag == _W_T:
            parts.append(node.text or "")
        elif node.tag == _W_TAB:
            parts.append(" ")
    return "".join(parts).strip()


def extract_docx(data: bytes) -> dict:
    """Paragraphs of word/document.xml in document order, with
    table rows as lines of cell text. The whole document is one
    page — Word has no fixed pagination without rendering."""
    with _open_office_zip(data, "DOCX") as archive:
        if "word/document.xml" not in archive.namelist():
            raise ValueError("This file does not look like a DOCX "
                             "document (missing word/document.xml)")
        root = _parse_xml(_read_part(archive, "word/document.xml",
                                     "DOCX"), "DOCX")
    lines: list[str] = []
    # Running length of "\n".join(lines), checked as each line
    # lands so an over-cap document is refused during extraction
    # instead of after the whole body has been walked and joined.
    joined_chars = 0

    def add_line(text: str) -> None:
        nonlocal joined_chars
        joined_chars += len(text) + (1 if lines else 0)
        check_total_chars(joined_chars)
        lines.append(text)

    body = root.find(f"{{{_W_NS}}}body")
    for element in (body if body is not None else root):
        if element.tag == _W_P:
            text = _docx_paragraph_text(element)
            if text:
                add_line(text)
        elif element.tag == _W_TBL:
            for row in element.iter(_W_TR):
                cells = []
                for cell in row.findall(_W_TC):
                    cell_text = " ".join(
                        t for t in (_docx_paragraph_text(p)
                                    for p in cell.iter(_W_P)) if t)
                    cells.append(cell_text)
                line = " | ".join(cells).strip()
                if line:
                    add_line(line)
    return {"pages": [{"page": 1, "text": "\n".join(lines)}],
            "extractor": "docx", "truncated": False}


def extract_pptx(data: bytes) -> dict:
    """One page per slide, in slide-number order (slide10 after
    slide2), so citations name the slide through the page field."""
    with _open_office_zip(data, "PPTX") as archive:
        names = archive.namelist()
        if "ppt/presentation.xml" not in names:
            raise ValueError("This file does not look like a PPTX "
                             "presentation (missing "
                             "ppt/presentation.xml)")
        slides = sorted(
            (int(match.group(1)), name)
            for name in names
            if (match := _SLIDE_PART.search(name)))
        if not slides:
            raise ValueError("This PPTX presentation contains no "
                             "slides")
        if len(slides) > _max_pptx_slides():
            raise ExtractedTextTooLargeError(
                f"This presentation has more than "
                f"{_max_pptx_slides():,} slides, over the ingestion "
                "limit. Split it into smaller presentations and "
                "upload those.")
        pages = []
        total_chars = 0        # extracted text across ALL slides
        total_part_bytes = 0   # uncompressed slide XML read so far
        for number, name in slides:
            info = archive.getinfo(name)
            total_part_bytes += info.file_size
            if total_part_bytes > _max_office_total_bytes():
                raise ExtractedTextTooLargeError(
                    "This presentation's slides are larger than "
                    "the ingestion limit in total. Split it into "
                    "smaller presentations and upload those.")
            root = _parse_xml(
                _read_part(archive, name, "PPTX", info), "PPTX")
            lines = []
            slide_chars = 0  # running length of "\n".join(lines)
            for paragraph in root.iter(_A_P):
                text = "".join(node.text or ""
                               for node in paragraph.iter(_A_T))
                if text.strip():
                    line = text.strip()
                    slide_chars += len(line) + (1 if lines else 0)
                    # The cap is on the document total, checked
                    # as each line lands: later slides are never
                    # parsed once the total is over the limit.
                    check_total_chars(total_chars + slide_chars)
                    lines.append(line)
            total_chars += slide_chars
            pages.append({"page": number, "text": "\n".join(lines)})
    return {"pages": pages, "extractor": "pptx",
            "truncated": False}
