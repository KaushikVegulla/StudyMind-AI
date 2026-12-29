from __future__ import annotations

import os

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ..repositories import get_repository
from ..services import embeddings, link_ingest, ocr, office_parser, rag
from ..services.auth import current_user_id
from ..services.chunking import chunk_page_text, with_children
from ..services.pdf_parser import (check_pages_within_caps,
                                   count_pages_needing_ocr,
                                   extract_document)
from ..services.text_caps import ExtractedTextTooLargeError

router = APIRouter(prefix="/documents", tags=["documents"])

PDF_MAGIC = b"%PDF-"
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_IMAGE_KINDS = {".jpg": ("jpeg", "image/jpeg", JPEG_MAGIC, "JPEG"),
                ".jpeg": ("jpeg", "image/jpeg", JPEG_MAGIC, "JPEG"),
                ".png": ("png", "image/png", PNG_MAGIC, "PNG")}

# Plain-text uploads: extension -> is-markdown. The whole file is a
# single page; Markdown gets a light syntax cleanup (see
# services/office_parser.py).
_TEXT_KINDS = {".txt": False, ".md": True}

# Office uploads: extension -> extractor function. Both formats are
# ZIP containers validated by their internal parts, never by the
# extension alone.
_OFFICE_KINDS = {".docx": office_parser.extract_docx,
                 ".pptx": office_parser.extract_pptx}


def _max_upload_bytes() -> int:
    try:
        mb = float(os.getenv("MAX_UPLOAD_MB") or 25)
    except ValueError:
        mb = 25.0
    return int(mb * 1024 * 1024)


# Uploads are read in bounded chunks and refused the moment the
# running total passes the size cap: an oversized file is never
# read whole into RAM first and only then measured.
_UPLOAD_READ_CHUNK_BYTES = 64 * 1024


async def _read_upload_limited(file: UploadFile, limit: int) -> bytes:
    """Stream an upload into memory up to ``limit`` bytes.

    Raises 413 as soon as the cap is exceeded, without reading
    the rest of the file, so peak memory stays at the cap plus
    one chunk no matter how large the upload actually is."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                413, f"File is larger than the "
                     f"{os.getenv('MAX_UPLOAD_MB') or 25} MB "
                     "upload limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _ingest_pages(repo, workspace: dict, filename: str,
                  pages: list[dict], extractor: str,
                  pages_needing_ocr: int = 0) -> dict:
    """Chunk, embed and store one document's pages.

    Shared by the PDF upload and the link-ingestion paths so both
    produce exactly the same document/chunk shapes — and therefore
    the same citations — downstream."""
    parents: list[dict] = []
    for page in pages:
        parents.extend(chunk_page_text(
            page["text"], page["page"],
            subject=workspace.get("name", ""),
            document=filename))
    # Parent-child retrieval: children are the searchable units, the
    # parents stay as their context. Flag off = parents only, exactly
    # the pre-existing behaviour.
    chunks = with_children(parents) if rag.parent_child_enabled() else parents

    # Embed at ingest time when a local embeddings runtime is
    # available, so vector search can run at question time. The
    # embedded text carries the Subject > Document > Section context
    # path; the stored chunk text stays the original wording for exact
    # citations. Without a runtime, chunks are stored with no
    # embedding and retrieval falls back to keyword mode (labelled).
    # Parent chunks that have children are not embedded: their
    # children represent them in search.
    if chunks and embeddings.embeddings_available():
        parents_with_children = {c.get("parent_ref") for c in chunks
                                 if c.get("parent_ref")}
        searchable = [c for c in chunks
                      if c.get("ref") not in parents_with_children]
        try:
            vectors = embeddings.embed_texts(
                [c.get("embedding_text") or c["text"] for c in searchable])
            for chunk, vector in zip(searchable, vectors):
                chunk["embedding"] = vector
        except RuntimeError:
            pass

    return repo.create_document(
        workspace["id"], filename, len(pages), chunks,
        extractor=extractor, pages_needing_ocr=pages_needing_ocr)


@router.get("")
def list_documents(workspace_id: str | None = None,
                   user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    if workspace_id and not repo.get_workspace(workspace_id,
                                               owner_id=user_id):
        raise HTTPException(404, "Workspace not found")
    return repo.list_documents(workspace_id, owner_id=user_id)


@router.delete("/{document_id}", status_code=204)
def delete_document(document_id: str,
                    user_id: str | None = Depends(current_user_id)):
    if not get_repository().delete_document(document_id,
                                            owner_id=user_id):
        raise HTTPException(404, "Document not found")


def _upload_photo(repo, workspace: dict, filename: str, data: bytes,
                  mime_type: str) -> dict:
    """A photo of a page of notes: one image, OCR'd into a 1-page
    document. When OCR is unavailable or cannot read the photo, the
    document is still created with zero chunks and an honest warning
    — exactly the pre-OCR scanned-page behaviour, never fake text."""
    if not ocr.ocr_available():
        document = _ingest_pages(repo, workspace, filename,
                                 [{"page": 1, "text": ""}],
                                 "ocr_unavailable", pages_needing_ocr=1)
        return {**document, "warning":
                "This photo could not be read: OCR needs a "
                "vision-capable AI provider and none is configured "
                "(a Gemini API key is required). The photo "
                "contributed nothing to your notes."}
    text = ocr.transcribe_image(data, mime_type)
    if not text:
        document = _ingest_pages(repo, workspace, filename,
                                 [{"page": 1, "text": ""}],
                                 ocr.EXTRACTOR_NAME, pages_needing_ocr=1)
        return {**document, "warning":
                "OCR was attempted on this photo but could not "
                "extract readable text from it, so it contributed "
                "nothing to your notes. A clearer, straighter photo "
                "with better lighting may work."}
    document = _ingest_pages(repo, workspace, filename,
                             [{"page": 1, "text": text}],
                             ocr.EXTRACTOR_NAME, pages_needing_ocr=0)
    return {**document, "ocr_pages": 1}


def _upload_extracted(repo, workspace: dict, filename: str,
                      extracted: dict) -> dict:
    """Ingest the pages of a text-bearing file (TXT/MD/DOCX/PPTX)
    through the shared pipeline. A file with no readable text still
    creates its document — with zero chunks and an honest warning,
    never invented content — and a document whose text hit the
    extraction cap says so."""
    document = _ingest_pages(repo, workspace, filename,
                             extracted["pages"], extracted["extractor"])
    warnings = []
    if extracted.get("truncated"):
        warnings.append(
            "This file's text was longer than the extraction limit, "
            "so only the first part was added to your notes.")
    if not document["chunk_count"]:
        warnings.append(
            "No readable text was found in this file, so it "
            "contributed nothing to your notes.")
    if warnings:
        document = {**document, "warning": " ".join(warnings)}
    return document


# -- synchronous processing helpers -----------------------------------------
# Extraction, OCR, embedding and the repository writes are CPU- /
# IO-blocking work. They live in plain sync helpers so the async
# endpoints can run them via run_in_threadpool and never block the
# event loop (one slow upload must not stall every other request).


def _process_text_upload(repo, workspace: dict, filename: str,
                         data: bytes, markdown: bool) -> dict:
    return _upload_extracted(
        repo, workspace, filename,
        office_parser.extract_text_file(data, markdown=markdown))


def _process_office_upload(repo, workspace: dict, filename: str,
                           data: bytes, extractor) -> dict:
    try:
        extracted = extractor(data)
    except ExtractedTextTooLargeError as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _upload_extracted(repo, workspace, filename, extracted)


def _process_pdf_upload(repo, workspace: dict, filename: str,
                        data: bytes) -> dict:
    try:
        extracted = extract_document(data)
    except ExtractedTextTooLargeError as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    pages = extracted["pages"]
    extractor = extracted["extractor"]
    pages_needing_ocr = count_pages_needing_ocr(pages)

    # Scanned pages: OCR the embedded page image (capped per
    # document) before giving up on them. The count is then recomputed
    # from what OCR actually filled — pages it could not read stay
    # counted, and the warning below says which case happened.
    ocr_info = None
    if pages_needing_ocr:
        ocr_info = ocr.enhance_pdf_pages(data, pages)
        pages = ocr_info["pages"]
        if ocr_info["ocr_pages"]:
            extractor = f"{extractor}+{ocr.EXTRACTOR_NAME}"
        pages_needing_ocr = count_pages_needing_ocr(pages)
        # OCR-filled text counts toward the same total cap the
        # text layer was held to during extraction.
        try:
            check_pages_within_caps(pages)
        except ExtractedTextTooLargeError as exc:
            raise HTTPException(413, str(exc)) from exc

    document = _ingest_pages(repo, workspace, filename, pages, extractor,
                             pages_needing_ocr=pages_needing_ocr)
    if ocr_info and ocr_info["ocr_pages"]:
        document = {**document, "ocr_pages": ocr_info["ocr_pages"]}
    if pages_needing_ocr:
        warning = (f"{pages_needing_ocr} of {len(pages)} page(s) "
                   "appeared to be scanned images with no readable "
                   "text, so they contributed nothing to your notes. ")
        if ocr_info is None or not ocr_info["available"]:
            warning += ("OCR could not be attempted: no "
                        "vision-capable AI provider is configured "
                        "(a Gemini API key is required).")
        elif ocr_info["capped_pages"]:
            warning += (f"OCR is capped at {ocr.pages_cap()} page(s) "
                        f"per document, so "
                        f"{ocr_info['capped_pages']} page(s) were not "
                        "attempted.")
        else:
            warning += ("OCR was attempted on those pages but could "
                        "not extract readable text from them.")
        document = {**document, "warning": warning}
    return document


@router.post("/upload", status_code=201)
async def upload_document(workspace_id: str, file: UploadFile = File(...),
                          user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    # Repository lookups can block on the database; keep them off
    # the event loop like the processing below.
    workspace = await run_in_threadpool(
        repo.get_workspace, workspace_id, owner_id=user_id)
    if not workspace:
        raise HTTPException(404, "Workspace not found")
    filename = file.filename or ""
    lowered = filename.lower()
    image_kind = next((v for ext, v in _IMAGE_KINDS.items()
                       if lowered.endswith(ext)), None)
    text_kind = next((v for ext, v in _TEXT_KINDS.items()
                      if lowered.endswith(ext)), None)
    office_kind = next((v for ext, v in _OFFICE_KINDS.items()
                        if lowered.endswith(ext)), None)
    is_pdf = lowered.endswith(".pdf")
    if not is_pdf and image_kind is None and text_kind is None \
            and office_kind is None:
        raise HTTPException(400, "Only PDF, JPG, PNG, DOCX, PPTX, "
                                 "TXT and MD uploads are supported")
    # Upload validation: size cap first (413, enforced while
    # streaming the body in, never after reading it whole), then
    # the magic bytes (400) — an extension alone proves nothing
    # about content. Extraction/embedding/storage then run in the
    # threadpool, off the event loop.
    data = await _read_upload_limited(file, _max_upload_bytes())
    if text_kind is not None:
        # A text file has no magic bytes of its own, but a known
        # binary signature at the head means the file is mislabelled
        # (a PDF/ZIP/image wearing a .txt name) — reject it like any
        # other content/extension mismatch.
        if data.startswith((PDF_MAGIC, office_parser.ZIP_MAGIC,
                            JPEG_MAGIC, PNG_MAGIC)):
            raise HTTPException(400, "This file does not look like "
                                     "a plain-text file")
        return await run_in_threadpool(
            _process_text_upload, repo, workspace, filename, data,
            text_kind)
    if office_kind is not None:
        return await run_in_threadpool(
            _process_office_upload, repo, workspace, filename, data,
            office_kind)
    if image_kind is not None:
        _, mime_type, magic, label = image_kind
        if not data.startswith(magic):
            raise HTTPException(400, f"This file does not look like a "
                                     f"{label} image")
        return await run_in_threadpool(
            _upload_photo, repo, workspace, filename, data, mime_type)
    if not data.startswith(PDF_MAGIC):
        raise HTTPException(400, "This file does not look like a PDF "
                                 "(missing %PDF- header)")
    return await run_in_threadpool(
        _process_pdf_upload, repo, workspace, filename, data)


class LinkIn(BaseModel):
    workspace_id: str
    url: str = Field(min_length=1, max_length=2048)


def _add_document_from_link(repo, workspace_id: str, url: str,
                            user_id: str | None) -> dict:
    """Sync half of link ingestion: fetch, extract, embed, store.
    Runs in the threadpool (see the endpoint) so the network fetch
    and embedding never block the event loop."""
    workspace = repo.get_workspace(workspace_id, owner_id=user_id)
    if not workspace:
        raise HTTPException(404, "Workspace not found")
    try:
        ingested = link_ingest.ingest_url(url)
    except link_ingest.LinkIngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    # The filename carries title + source URL, so the existing
    # citation shape (document name + segment/page) names the source
    # with no schema change.
    filename = f"{ingested['title']} ({ingested['source_url']})"[:500]
    document = _ingest_pages(repo, workspace, filename,
                             ingested["pages"], ingested["extractor"])
    if not document["chunk_count"]:
        raise HTTPException(
            400, "Nothing readable could be extracted from this link")
    return {**document, "source_url": ingested["source_url"],
            "title": ingested["title"]}


@router.post("/from-link", status_code=201)
async def add_document_from_link(body: LinkIn,
                                 user_id: str | None = Depends(current_user_id)):
    """Add a web page or YouTube video as a citable document.

    Fetching and transcript retrieval are SSRF-guarded and bounded
    (see services/link_ingest.py); a source with no readable text or
    no captions is an honest 400, never invented content."""
    return await run_in_threadpool(
        _add_document_from_link, get_repository(), body.workspace_id,
        body.url, user_id)
