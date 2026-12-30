"""Batch 4 Runner-up 1: DOCX / PPTX / TXT / MD upload ingestion.

The Office fixtures are assembled in-test with ``zipfile`` from raw
XML strings — no binary fixtures, no new dependencies, mirroring
how the real formats are built (a ZIP of XML parts). The behaviours
pinned here:

- .txt and .md uploads become citable 1-page documents (extractor
  ``text`` / ``markdown``) and chat cites them;
- a .docx keeps paragraph order (including split runs and table
  cell text) and chat cites it;
- a .pptx maps slides to pages in slide-number order (slide 10
  after slide 2), so a citation names the slide;
- content is validated, not the extension: a mislabelled or corrupt
  Office file is a 400 in the existing style;
- an empty file creates a document with zero chunks and the
  no-readable-text warning — never fake chunks;
- a ZIP part with an absurd uncompressed size is refused before it
  is read, and extracted text past the cap is truncated WITH a
  warning.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository

client = TestClient(app)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"

CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
    'content-types"></Types>')

TXT_TEXT = (
    "Photosynthesis is the process by which green plants convert "
    "sunlight, water and carbon dioxide into oxygen and glucose. "
    "It takes place in chloroplasts, using the pigment chlorophyll, "
    "and it sustains nearly all life on Earth directly or indirectly.")

MD_TEXT = (
    "# Cell Biology\n\n"
    "**Mitochondria** are the powerhouse of the cell: they generate "
    "most of the chemical energy, stored as `ATP`, that the cell "
    "needs to drive its biochemical reactions and to stay alive.")


def _workspace(name="Office Tests"):
    repo = get_repository()
    return repo.create_workspace(name, "isolated", owner_id=TEST_USER_ID)


def _upload(ws_id, filename, data, mime="application/octet-stream"):
    return client.post("/api/documents/upload",
                       params={"workspace_id": ws_id},
                       files={"file": (filename, data, mime)})


def _docx(paragraphs, table_rows=None, split_runs=False) -> bytes:
    """A minimal valid DOCX: [Content_Types].xml + word/document.xml
    with one w:p per paragraph (optionally with the text split
    across two runs, as Word does) and an optional w:tbl."""
    body = ""
    for text in paragraphs:
        if split_runs:
            half = len(text) // 2
            body += (f"<w:p><w:r><w:t>{text[:half]}</w:t></w:r>"
                     f"<w:r><w:t>{text[half:]}</w:t></w:r></w:p>")
        else:
            body += f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
    if table_rows:
        rows = ""
        for row in table_rows:
            cells = "".join(
                f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>"
                for cell in row)
            rows += f"<w:tr>{cells}</w:tr>"
        body += f"<w:tbl>{rows}</w:tbl>"
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body>'
        "</w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("word/document.xml", document)
    return buf.getvalue()


def _pptx(slides: dict[int, list[str]]) -> bytes:
    """A minimal valid PPTX: one ppt/slides/slideN.xml per entry of
    ``slides`` (slide number -> paragraph texts)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("ppt/presentation.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f'<p:presentation xmlns:p="{P_NS}"></p:presentation>')
        for number, paragraphs in slides.items():
            paras = "".join(
                f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>"
                for text in paragraphs)
            zf.writestr(
                f"ppt/slides/slide{number}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                f'<p:sld xmlns:a="{A_NS}" xmlns:p="{P_NS}">'
                f"<p:cSld><p:spTree><p:sp><p:txBody>{paras}"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
    return buf.getvalue()


def _ask(ws_id, question):
    r = client.post("/api/chat/ask",
                    json={"question": question, "workspace_id": ws_id})
    assert r.status_code == 200
    return r.json()


# -- plain text ---------------------------------------------------------------

def test_txt_upload_becomes_cited_document():
    ws = _workspace("TXT Upload")
    r = _upload(ws["id"], "bio.txt", TXT_TEXT.encode(),
                "text/plain")
    assert r.status_code == 201
    body = r.json()
    assert body["extractor"] == "text"
    assert body["pages"] == 1
    assert body["chunk_count"] > 0
    assert body["warning"] is None

    chat = _ask(ws["id"], "What is photosynthesis?")
    citations = chat["citations"]
    assert citations, "expected a citation to the text document"
    assert citations[0]["document"] == "bio.txt"
    assert citations[0]["page"] == 1
    assert "photosynthesis" in citations[0]["text"].lower()


def test_txt_latin1_fallback():
    ws = _workspace("TXT Latin1")
    data = ("La photosynthèse se déroule dans les chloroplastes "
            "des cellules végétales, où la lumière du soleil est "
            "convertie en énergie chimique stockée sous forme de "
            "glucose pendant la journée entière.").encode("latin-1")
    r = _upload(ws["id"], "notes.txt", data, "text/plain")
    assert r.status_code == 201
    assert r.json()["chunk_count"] > 0


def test_md_upload_becomes_cited_document():
    ws = _workspace("MD Upload")
    r = _upload(ws["id"], "cells.md", MD_TEXT.encode(),
                "text/markdown")
    assert r.status_code == 201
    body = r.json()
    assert body["extractor"] == "markdown"
    assert body["pages"] == 1
    assert body["chunk_count"] > 0

    chat = _ask(ws["id"], "What do mitochondria generate?")
    citations = chat["citations"]
    assert citations, "expected a citation to the markdown document"
    assert citations[0]["document"] == "cells.md"
    assert "mitochondria" in citations[0]["text"].lower()
    # The light cleanup unwrapped the emphasis/code markers.
    assert "**" not in citations[0]["text"]
    assert "`" not in citations[0]["text"]


def test_text_upload_rejects_binary_content():
    ws = _workspace("TXT Mislabelled")
    # A PDF wearing a .txt name is mislabelled content, not text.
    r = _upload(ws["id"], "notes.txt", b"%PDF-1.4 real pdf bytes",
                "text/plain")
    assert r.status_code == 400
    # A ZIP (Office) container wearing a .md name likewise.
    r = _upload(ws["id"], "notes.md", _docx(DOCX_PARAGRAPHS),
                "text/markdown")
    assert r.status_code == 400


def test_empty_txt_warns_and_stores_no_chunks():
    ws = _workspace("TXT Empty")
    r = _upload(ws["id"], "empty.txt", b"   \n  ", "text/plain")
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_count"] == 0
    assert "No readable text" in body["warning"]
    assert get_repository().list_chunks(ws["id"], owner_id=TEST_USER_ID) == []


# -- DOCX ---------------------------------------------------------------------

DOCX_PARAGRAPHS = [
    "Alpha: the mitochondria is the powerhouse of the cell and "
    "generates most of its ATP supply through oxidative "
    "phosphorylation in the inner membrane.",
    "Beta: the Golgi apparatus modifies, sorts and packages "
    "proteins and lipids it receives from the endoplasmic reticulum "
    "for transport to their destinations.",
    "Gamma: ribosomes are the molecular machines that synthesise "
    "proteins by translating messenger RNA sequences into chains of "
    "amino acids."]


def test_docx_upload_order_table_and_citation():
    ws = _workspace("DOCX Upload")
    data = _docx(DOCX_PARAGRAPHS, split_runs=True,
                 table_rows=[["Organelle", "Function"],
                             ["Nucleus", "Stores the DNA"]])
    r = _upload(ws["id"], "cells.docx", data)
    assert r.status_code == 201
    body = r.json()
    assert body["extractor"] == "docx"
    assert body["pages"] == 1
    assert body["chunk_count"] > 0

    # Paragraph order (and the table text) survives extraction:
    # the stored chunk text is the concatenation in document order.
    chunks = get_repository().list_chunks(ws["id"], owner_id=TEST_USER_ID)
    joined = " ".join(c["text"] for c in chunks)
    positions = [joined.index(word)
                 for word in ("Alpha", "Beta", "Gamma", "Nucleus")]
    assert positions == sorted(positions)

    chat = _ask(ws["id"], "What does the Golgi apparatus do?")
    citations = chat["citations"]
    assert citations, "expected a citation to the docx document"
    assert citations[0]["document"] == "cells.docx"
    assert "golgi" in citations[0]["text"].lower()


def test_docx_rejects_mislabelled_content():
    ws = _workspace("DOCX Mislabelled")
    # A PDF wearing a .docx name.
    r = _upload(ws["id"], "fake.docx", b"%PDF-1.4 not a docx")
    assert r.status_code == 400
    # Plain text wearing a .docx name.
    r = _upload(ws["id"], "fake.docx", b"just some plain text")
    assert r.status_code == 400
    # A real ZIP, but a PPTX inside a .docx name (no document.xml).
    r = _upload(ws["id"], "fake.docx", _pptx({1: ["Some slide text"]}))
    assert r.status_code == 400
    assert "DOCX" in r.json()["detail"]


def test_docx_zip_entry_size_guard(monkeypatch):
    monkeypatch.setenv("MAX_ZIP_ENTRY_BYTES", "64")
    ws = _workspace("DOCX Oversized Part")
    r = _upload(ws["id"], "big.docx", _docx(DOCX_PARAGRAPHS))
    assert r.status_code == 400
    assert "implausibly large" in r.json()["detail"]


# -- PPTX ---------------------------------------------------------------------

def test_pptx_slides_become_pages_in_number_order():
    ws = _workspace("PPTX Upload")
    slides = {
        1: ["Introduction: osmosis is the movement of water across "
            "a semipermeable membrane from a dilute solution to a "
            "concentrated one."],
        2: ["Diffusion moves particles from an area of high "
            "concentration to an area of low concentration until "
            "they are evenly spread out."],
        10: ["Active transport moves substances against their "
             "concentration gradient and requires energy in the "
             "form of ATP from respiration."],
    }
    r = _upload(ws["id"], "transport.pptx", _pptx(slides))
    assert r.status_code == 201
    body = r.json()
    assert body["extractor"] == "pptx"
    assert body["pages"] == 3
    assert body["chunk_count"] > 0

    # One page per slide, keyed by slide number: 1, 2, 10 — the
    # numeric order, not the lexicographic one.
    chunks = get_repository().list_chunks(ws["id"], owner_id=TEST_USER_ID)
    by_page = {c["page"]: c["text"] for c in chunks}
    assert set(by_page) == {1, 2, 10}
    assert "osmosis" in by_page[1].lower()
    assert "diffusion" in by_page[2].lower()
    assert "active transport" in by_page[10].lower()

    chat = _ask(ws["id"], "What is diffusion?")
    citations = chat["citations"]
    assert citations, "expected a citation to the pptx document"
    assert citations[0]["document"] == "transport.pptx"
    assert citations[0]["page"] == 2


def test_pptx_rejects_mislabelled_content():
    ws = _workspace("PPTX Mislabelled")
    # A DOCX wearing a .pptx name (no presentation.xml).
    r = _upload(ws["id"], "fake.pptx", _docx(DOCX_PARAGRAPHS))
    assert r.status_code == 400
    assert "PPTX" in r.json()["detail"]
    # Not a ZIP at all.
    r = _upload(ws["id"], "fake.pptx", b"definitely not a zip")
    assert r.status_code == 400


# -- extracted-text cap ---------------------------------------------------------

def test_extracted_text_cap_truncates_with_warning(monkeypatch):
    monkeypatch.setenv("MAX_EXTRACTED_TEXT_CHARS", "120")
    ws = _workspace("TXT Truncated")
    r = _upload(ws["id"], "long.txt", TXT_TEXT.encode(), "text/plain")
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_count"] > 0
    assert "extraction limit" in body["warning"]
