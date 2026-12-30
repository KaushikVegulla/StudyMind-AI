"""Gap 4 (Batch 4): OCR for photos of handwritten notes and scanned
PDF pages, via the LLM provider's vision capability.

Every vision call is mocked (``ocr.transcribe_image`` or, for the
provider-level tests, ``llm``'s HTTP post) — the suite never touches
the network. The behaviours pinned here:

- a photo upload becomes a citable 1-page document whose text is the
  OCR transcription, and chat cites it;
- image magic bytes are validated like the PDF magic bytes are;
- a scanned PDF page (no text layer, one embedded image) is filled
  by OCR and stops counting as ``pages_needing_ocr``;
- the per-document OCR cap bounds the number of vision calls;
- vision failure / no provider keeps the honest old behaviour:
  zero chunks, the page still counted, and a warning that says OCR
  was attempted (or unavailable) — never invented text;
- the transcription prompt demands faithfulness.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import base64
import io

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_USER_ID

from app.main import app
from app.repositories import get_repository
from app.services import llm, ocr, pdf_parser

client = TestClient(app)

# A real (tiny, 1x1) JPEG — the magic bytes are genuine.
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP////////////////////////////////"
    "//////////////////////////////////////////////////2wBDAf////////"
    "///////////////////////////////////////////////////////////////"
    "////////wAARCAABAAEDASIAAhEBAxEB/8QAFAABAAAAAAAAAAAAAAAAAAAACf/"
    "EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/8QAFBEB"
    "AAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AvwH/2Q==")

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

HANDWRITTEN_TEXT = (
    "Point estimation: point estimation is a statistical method used "
    "to estimate an unknown population parameter using a single value. "
    "A confidence interval is a range of values used to estimate an "
    "unknown population parameter.")


def _workspace(name="OCR Tests"):
    repo = get_repository()
    return repo.create_workspace(name, "isolated", owner_id=TEST_USER_ID)


def _scanned_pdf(pages_with_images: int = 1) -> bytes:
    """A PDF whose pages have no text layer and one embedded image
    each — the shape a scanner produces. Built with pypdf only: the
    image is a 2x2 RGB XObject (FlateDecode), which pypdf extracts
    back out as a PNG."""
    from pypdf import PdfWriter
    from pypdf.generic import (DecodedStreamObject, DictionaryObject,
                               NameObject, NumberObject)
    writer = PdfWriter()
    for _ in range(pages_with_images):
        page = writer.add_blank_page(width=200, height=200)
        img = DecodedStreamObject()
        img.set_data(bytes([255, 0, 0, 0, 255, 0,
                            0, 0, 255, 255, 255, 0]))  # 2x2 RGB
        img.update({NameObject("/Type"): NameObject("/XObject"),
                    NameObject("/Subtype"): NameObject("/Image"),
                    NameObject("/Width"): NumberObject(2),
                    NameObject("/Height"): NumberObject(2),
                    NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                    NameObject("/BitsPerComponent"): NumberObject(8)})
        xobjects = DictionaryObject()
        xobjects[NameObject("/Im1")] = writer._add_object(img)
        resources = DictionaryObject()
        resources[NameObject("/XObject")] = xobjects
        page[NameObject("/Resources")] = resources
        content = DecodedStreamObject()
        content.set_data(b"q 200 0 0 200 0 0 cm /Im1 Do Q")
        page[NameObject("/Contents")] = content
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def fake_ocr(monkeypatch):
    """OCR is available and returns the handwritten text; records
    the (bytes, mime) of every image it was asked to read."""
    calls = []

    def fake_transcribe(image_bytes, mime_type):
        calls.append((image_bytes, mime_type))
        return HANDWRITTEN_TEXT

    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "transcribe_image", fake_transcribe)
    return calls


# -- photo ingestion ---------------------------------------------------------

def test_photo_upload_becomes_cited_document(fake_ocr):
    ws = _workspace("OCR Photo")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.jpg", TINY_JPEG, "image/jpeg")})
    assert r.status_code == 201
    body = r.json()
    assert body["extractor"] == "ocr_gemini"
    assert body["pages"] == 1
    assert body["pages_needing_ocr"] == 0
    assert body["chunk_count"] > 0
    assert body["ocr_pages"] == 1
    assert len(fake_ocr) == 1
    assert fake_ocr[0][1] == "image/jpeg"

    chat = client.post("/api/chat/ask",
                       json={"question": "What is point estimation?",
                             "workspace_id": ws["id"]})
    assert chat.status_code == 200
    citations = chat.json()["citations"]
    assert citations, "expected a citation to the photo document"
    assert citations[0]["document"] == "notes.jpg"
    assert "point estimation" in citations[0]["text"].lower()


def test_photo_upload_png(fake_ocr):
    ws = _workspace("OCR Photo PNG")
    png = PNG_MAGIC + b"not-really-a-png-but-magic-is-right"
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.png", png, "image/png")})
    assert r.status_code == 201
    assert r.json()["chunk_count"] > 0
    assert fake_ocr[0][1] == "image/png"


def test_photo_upload_rejects_fake_jpeg():
    ws = _workspace("OCR Fake Photo")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.jpg", b"this is not a jpeg",
                                    "image/jpeg")})
    assert r.status_code == 400
    # A PDF wearing a .jpg name is rejected too: magic must match.
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.jpg", b"%PDF-1.4 real pdf",
                                    "image/jpeg")})
    assert r.status_code == 400


def test_photo_upload_vision_failure_is_honest(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "transcribe_image", lambda b, m: None)
    ws = _workspace("OCR Photo Fail")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.jpg", TINY_JPEG, "image/jpeg")})
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_count"] == 0
    assert body["pages_needing_ocr"] == 1
    assert "OCR was attempted" in body["warning"]


def test_photo_upload_no_provider_is_honest(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_available", lambda: False)
    ws = _workspace("OCR Photo No Key")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("notes.jpg", TINY_JPEG, "image/jpeg")})
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_count"] == 0
    assert body["pages_needing_ocr"] == 1
    assert "none is configured" in body["warning"]


# -- scanned PDF pages --------------------------------------------------------

def test_scanned_pdf_page_filled_by_ocr(fake_ocr):
    ws = _workspace("OCR Scanned PDF")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("scan.pdf", _scanned_pdf(1),
                                    "application/pdf")})
    assert r.status_code == 201
    body = r.json()
    assert body["pages_needing_ocr"] == 0
    assert body["chunk_count"] > 0
    assert body["ocr_pages"] == 1
    assert "ocr_gemini" in body["extractor"]
    assert body["warning"] is None
    # The embedded image reached OCR as a PNG (pypdf's extraction).
    assert len(fake_ocr) == 1
    assert fake_ocr[0][1] == "image/png"
    assert fake_ocr[0][0].startswith(PNG_MAGIC)


def test_scanned_pdf_ocr_cap_is_enforced(fake_ocr, monkeypatch):
    monkeypatch.setenv("OCR_PAGES_PER_DOCUMENT", "2")
    ws = _workspace("OCR Cap")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("scan.pdf", _scanned_pdf(3),
                                    "application/pdf")})
    assert r.status_code == 201
    body = r.json()
    assert len(fake_ocr) == 2  # at most the cap, never all 3
    assert body["ocr_pages"] == 2
    assert body["pages_needing_ocr"] == 1
    assert "capped" in body["warning"]


def test_scanned_pdf_vision_failure_keeps_old_behaviour(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "transcribe_image", lambda b, m: None)
    ws = _workspace("OCR Scanned Fail")
    r = client.post("/api/documents/upload",
                    params={"workspace_id": ws["id"]},
                    files={"file": ("scan.pdf", _scanned_pdf(1),
                                    "application/pdf")})
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_count"] == 0
    assert body["pages_needing_ocr"] == 1
    assert body["extractor"] == "pypdf"
    assert "OCR was attempted" in body["warning"]


def test_extract_page_image_roundtrip():
    data = _scanned_pdf(1)
    image = pdf_parser.extract_page_image(data, 1)
    assert image is not None
    assert image[1] == "image/png"
    assert image[0].startswith(PNG_MAGIC)
    assert pdf_parser.extract_page_image(data, 99) is None


# -- the OCR service itself ----------------------------------------------------

def test_transcription_prompt_demands_faithfulness():
    prompt = ocr.TRANSCRIPTION_PROMPT.lower()
    assert "faithfully" in prompt
    assert "do not complete, correct" in prompt
    assert "output only the transcription" in prompt


def test_transcribe_image_rejects_implausibly_short_output(monkeypatch):
    monkeypatch.setattr(llm, "generate_vision", lambda p, b, m: "Z = x")
    assert ocr.transcribe_image(b"img", "image/jpeg") is None
    monkeypatch.setattr(llm, "generate_vision",
                        lambda p, b, m: HANDWRITTEN_TEXT)
    assert ocr.transcribe_image(b"img", "image/jpeg") == HANDWRITTEN_TEXT
    monkeypatch.setattr(llm, "generate_vision", lambda p, b, m: None)
    assert ocr.transcribe_image(b"img", "image/jpeg") is None


def test_pages_cap_env(monkeypatch):
    monkeypatch.delenv("OCR_PAGES_PER_DOCUMENT", raising=False)
    assert ocr.pages_cap() == 10
    monkeypatch.setenv("OCR_PAGES_PER_DOCUMENT", "3")
    assert ocr.pages_cap() == 3
    monkeypatch.setenv("OCR_PAGES_PER_DOCUMENT", "junk")
    assert ocr.pages_cap() == 10


# -- the vision provider layer --------------------------------------------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_gemini_vision_posts_inline_image(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    seen = {}

    def fake_post(url, headers=None, payload=None, **kwargs):
        seen["url"] = url
        seen["payload"] = payload
        return _FakeResponse({"candidates": [{"content": {
            "parts": [{"text": HANDWRITTEN_TEXT}]}}]})

    monkeypatch.setattr(llm, "_post", fake_post)
    out = llm.generate_vision("prompt", TINY_JPEG, "image/jpeg")
    assert out == HANDWRITTEN_TEXT
    parts = seen["payload"]["contents"][0]["parts"]
    assert parts[0] == {"text": "prompt"}
    assert parts[1]["inline_data"]["mime_type"] == "image/jpeg"
    assert base64.b64decode(parts[1]["inline_data"]["data"]) == TINY_JPEG


def test_vision_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert llm.vision_provider_available() is False
    assert ocr.ocr_available() is False
    assert llm.generate_vision("p", TINY_JPEG, "image/jpeg") is None


def test_groq_text_model_is_not_vision(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    # The default Groq model is text-only: vision must honestly
    # report unavailable rather than send it an image it cannot see.
    assert llm.vision_provider_available() is False
    monkeypatch.setenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")
    assert llm.vision_provider_available() is True
