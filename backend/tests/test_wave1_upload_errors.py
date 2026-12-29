"""Wave 1 backend: streamed upload cap, extracted-text caps,
threadpool offload, and JSON 500s inside the CORS boundary.

Pinned behaviours:

- an oversized upload is refused 413 while streaming in, in
  64 KB chunks, without reading the rest of the file (unit-level:
  the fake upload records how much was actually pulled);
- DOCX/PPTX/PDF extracted text over the total cap
  (``MAX_EXTRACTED_TEXT_CHARS``) is a readable 413 — for PPTX the
  cap is on the total across slides, not per slide — and a PDF
  over ``MAX_PDF_PAGES`` is refused before extraction;
- upload/link processing (extraction, embedding, storage) runs
  via ``run_in_threadpool``, off the event loop;
- an unhandled error answers ``{"detail": "Internal server
  error"}`` as JSON WITH CORS (and security) headers, leaks no
  internal detail, and is logged server-side.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import asyncio
import io
import logging
import zipfile

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository
from app.routers import documents as documents_router
from app.services import link_ingest

client = TestClient(app)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"

CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
    'content-types"></Types>')


def _workspace(name):
    return get_repository().create_workspace(
        name, "isolated", owner_id=TEST_USER_ID)


def _upload(ws_id, filename, data, mime="application/octet-stream"):
    return client.post("/api/documents/upload",
                       params={"workspace_id": ws_id},
                       files={"file": (filename, data, mime)})


def _docx(paragraphs) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"
                   for t in paragraphs)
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
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("ppt/presentation.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    f'<p:presentation xmlns:p="{P_NS}"></p:presentation>')
        for number, paragraphs in slides.items():
            paras = "".join(
                f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>"
                for t in paragraphs)
            zf.writestr(
                f"ppt/slides/slide{number}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                f'<p:sld xmlns:a="{A_NS}" xmlns:p="{P_NS}">'
                f"<p:cSld><p:spTree><p:sp><p:txBody>{paras}"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
    return buf.getvalue()


def _pdf(pages_text: list[str]) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import (DecodedStreamObject, DictionaryObject,
                               NameObject)
    writer = PdfWriter()
    for text in pages_text:
        page = writer.add_blank_page(width=612, height=792)
        if not text:
            continue
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = stream
        font = DictionaryObject()
        font.update({NameObject("/Type"): NameObject("/Font"),
                     NameObject("/Subtype"): NameObject("/Type1"),
                     NameObject("/BaseFont"): NameObject("/Helvetica")})
        fonts = DictionaryObject()
        fonts[NameObject("/F1")] = font
        resources = DictionaryObject()
        resources[NameObject("/Font")] = fonts
        page[NameObject("/Resources")] = resources
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# -- streamed upload size cap -------------------------------------------------

class _FakeUpload:
    """An UploadFile stand-in recording every read: sizes asked
    for and bytes actually handed out."""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0
        self.read_sizes = []
        self.bytes_handed_out = 0

    async def read(self, size=-1):
        self.read_sizes.append(size)
        if size is None or size < 0:
            size = len(self._data) - self._pos
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        self.bytes_handed_out += len(chunk)
        return chunk


def test_oversized_upload_aborts_early_while_streaming():
    limit = 100_000
    fake = _FakeUpload(b"x" * 5_000_000)
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(documents_router._read_upload_limited(fake, limit))
    assert excinfo.value.status_code == 413
    # Read in bounded 64 KB chunks, and stopped as soon as the cap
    # was crossed: at most one chunk past the limit was pulled,
    # never the whole 5 MB file.
    assert set(fake.read_sizes) == {64 * 1024}
    assert fake.bytes_handed_out <= limit + 64 * 1024
    assert fake.bytes_handed_out < 5_000_000


def test_upload_at_exactly_the_limit_is_accepted():
    data = b"y" * 100_000
    fake = _FakeUpload(data)
    assert asyncio.run(
        documents_router._read_upload_limited(fake, 100_000)) == data


def test_oversized_upload_is_413_via_api(monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_MB", "0.001")  # about 1 KB
    ws = _workspace("Wave1 Oversized")
    r = _upload(ws["id"], "notes.txt", b"word " * 1000, "text/plain")
    assert r.status_code == 413
    assert "upload limit" in r.json()["detail"]


# -- extracted-text total caps --------------------------------------------------

def test_docx_over_total_text_cap_is_413(monkeypatch):
    monkeypatch.setenv("MAX_EXTRACTED_TEXT_CHARS", "200")
    ws = _workspace("Wave1 DOCX Cap")
    # Each paragraph is under the cap; together they pass it.
    data = _docx(["alpha " * 25, "beta " * 25])
    r = _upload(ws["id"], "long.docx", data)
    assert r.status_code == 413
    assert "ingestion limit" in r.json()["detail"]


def test_pptx_cap_is_on_total_across_slides(monkeypatch):
    monkeypatch.setenv("MAX_EXTRACTED_TEXT_CHARS", "200")
    ws = _workspace("Wave1 PPTX Cap")
    # Three slides of ~90 chars each: no slide alone breaks the
    # cap, the document total does.
    slides = {n: [f"slide {n} " + "content " * 10] for n in (1, 2, 3)}
    r = _upload(ws["id"], "deck.pptx", _pptx(slides))
    assert r.status_code == 413
    assert "ingestion limit" in r.json()["detail"]


def test_pptx_under_total_cap_still_uploads(monkeypatch):
    monkeypatch.setenv("MAX_EXTRACTED_TEXT_CHARS", "200")
    ws = _workspace("Wave1 PPTX Under Cap")
    slides = {1: ["Osmosis moves water across a membrane."],
              2: ["Diffusion spreads particles out evenly."]}
    r = _upload(ws["id"], "deck.pptx", _pptx(slides))
    assert r.status_code == 201
    assert r.json()["pages"] == 2


def test_pdf_over_total_text_cap_is_413(monkeypatch):
    monkeypatch.setenv("MAX_EXTRACTED_TEXT_CHARS", "100")
    ws = _workspace("Wave1 PDF Text Cap")
    # Two pages, each under the cap alone, over it together.
    page = "Stacks and queues are two basic linear data structures."
    r = _upload(ws["id"], "notes.pdf", _pdf([page, page]),
                "application/pdf")
    assert r.status_code == 413
    assert "ingestion limit" in r.json()["detail"]


def test_pdf_over_page_cap_is_413(monkeypatch):
    monkeypatch.setenv("MAX_PDF_PAGES", "2")
    ws = _workspace("Wave1 PDF Page Cap")
    r = _upload(ws["id"], "notes.pdf", _pdf(["", "", ""]),
                "application/pdf")
    assert r.status_code == 413
    assert "pages" in r.json()["detail"]


# -- threadpool offload ---------------------------------------------------------

def _recording_threadpool(monkeypatch):
    calls = []
    real = documents_router.run_in_threadpool

    async def recording(func, *args, **kwargs):
        calls.append(func)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(documents_router, "run_in_threadpool",
                        recording)
    return calls


def test_upload_processing_runs_in_threadpool(monkeypatch):
    calls = _recording_threadpool(monkeypatch)
    ws = _workspace("Wave1 Threadpool Upload")
    text = ("Photosynthesis converts sunlight water and carbon "
            "dioxide into oxygen and glucose in chloroplasts.")
    r = _upload(ws["id"], "bio.txt", text.encode(), "text/plain")
    assert r.status_code == 201
    # The extraction/ingest helper (not just the workspace lookup)
    # went through the threadpool.
    assert documents_router._process_text_upload in calls


def test_link_ingestion_runs_in_threadpool(monkeypatch):
    calls = _recording_threadpool(monkeypatch)
    monkeypatch.setattr(
        link_ingest, "ingest_url",
        lambda url: {
            "title": "Linked Notes",
            "source_url": url,
            "pages": [{"page": 1, "text":
                       "Mitochondria generate most of the chemical "
                       "energy stored as ATP that the cell needs."}],
            "extractor": "web_link"})
    ws = _workspace("Wave1 Threadpool Link")
    r = client.post("/api/documents/from-link",
                    json={"workspace_id": ws["id"],
                          "url": "https://example.com/notes"})
    assert r.status_code == 201
    assert documents_router._add_document_from_link in calls


# -- JSON 500 inside the CORS boundary ------------------------------------------

def test_unhandled_error_is_json_500_with_cors(monkeypatch, caplog):
    def boom():
        raise RuntimeError("secret internal detail: db password xyz")

    monkeypatch.setattr(documents_router, "get_repository", boom)
    with caplog.at_level(logging.ERROR, logger="app.main"):
        r = client.get("/api/documents",
                       headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Internal server error"}
    # No internal detail leaks to the client...
    assert "secret" not in r.text
    # ...the 500 still carries CORS + security headers (it was
    # produced inside those middlewares, not by Starlette's
    # outermost ServerErrorMiddleware)...
    assert r.headers["access-control-allow-origin"] == \
        "http://localhost:5173"
    assert r.headers["x-content-type-options"] == "nosniff"
    # ...and the real exception is logged server-side.
    assert "Unhandled error" in caplog.text
    assert "secret internal detail" in caplog.text
