from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor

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

logger = logging.getLogger(__name__)

# Async ingestion: embedding a large document inside the upload
# request is what timed out / OOM-killed the free-tier instance
# (a 259 KB DOCX is ~184 searchable chunks). Above this many
# searchable chunks the document is stored as "processing" with its
# chunks unembedded, the upload returns immediately, and a
# background job embeds the chunks and flips it to "ready".
# Small documents keep the synchronous path exactly as before.
ASYNC_INGEST_SEARCHABLE_THRESHOLD = 24
# Chunks embedded (and written) per background batch, so progress
# is persisted incrementally and peak memory stays bounded. The
# hosted Gemini batches follow embeddings.gemini_batch_size()
# (default 20 — quota is metered per text, see embeddings.py);
# local runtimes keep the smaller batch.
INGEST_EMBED_BATCH_SIZE = 16

# One worker: embedding jobs queue instead of competing for the
# small instance's memory/CPU, and the single shared database
# connection (repositories lock around it) sees one writer at a
# time. The job lives in this process — if the process restarts
# mid-ingest the document stays "processing" until the stale sweep
# in list_documents marks it "failed" (interrupted) after 20
# minutes, and the owner re-uploads. There is deliberately no
# durable queue at this scale.
_ingest_executor = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="studymind-ingest")


def _submit_ingest(fn, *args) -> None:
    """Schedule a background ingest job. Module-level indirection
    so tests can capture the job instead of running it."""
    _ingest_executor.submit(fn, *args)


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


def _embedding_text(workspace_name: str, filename: str,
                    chunk: dict) -> str:
    """Rebuild a stored chunk's embedding text: the Subject >
    Document > Section context path over the original wording,
    exactly as chunking built it at ingest (the stored chunk keeps
    only the original text, for exact citations)."""
    context_path = " > ".join(
        part for part in [workspace_name.strip(), filename.strip(),
                          (chunk.get("section") or "").strip()] if part)
    if not context_path:
        return chunk["text"]
    return f"{context_path}\n{chunk['text']}"


def _finish_ingest(repo, document_id: str, workspace_name: str,
                   filename: str, warning: str | None) -> None:
    """Background half of async ingestion: embed a processing
    document's searchable chunks in batches, persisting each batch,
    then mark it ready.

    Only searchable chunks still missing an embedding are embedded,
    so a retry after a partial success spends quota only on the
    gap. Failure honesty: an embedding RuntimeError (no runtime
    could serve) still marks the document ready, preserving every
    vector already stored (prior runs and this one) and warning
    accurately — keyword fallback when none embedded, incomplete
    embeddings with counts when some are. Destroying good vectors
    because a later batch hit quota would make search worse, not
    honester; the warning plus Retry embeddings is the contract.
    Any other exception marks it
    failed with a readable error and no internal detail, and is
    logged with its traceback. Status transitions are guarded to
    documents still "processing" in the repository, so a document
    the stale sweep already marked failed is never resurrected by
    a late-finishing job. A document deleted while processing
    simply has nothing left to finish."""
    try:
        chunks = repo.get_document_chunks(document_id)
        if not chunks:
            return  # deleted while processing; nothing to finish
        parents_with_children = {c.get("parent_id") for c in chunks
                                 if c.get("parent_id")}
        # Parent chunks that have children are not embedded: their
        # children represent them in search.
        searchable = [c for c in chunks
                      if c.get("parent_id")
                      or c["id"] not in parents_with_children]
        missing = [c for c in searchable if not c.get("embedding")]
        embedded_count = len(searchable) - len(missing)
        batch_size = (embeddings.gemini_batch_size()
                      if embeddings.active_embedder_name() == "gemini"
                      else INGEST_EMBED_BATCH_SIZE)
        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            try:
                vectors = embeddings.embed_texts(
                    [_embedding_text(workspace_name, filename, c)
                     for c in batch])
            except RuntimeError as exc:
                # No embeddings runtime could serve the rest:
                # ready, preserving vectors already stored, with
                # a warning that matches reality. (Only the embed
                # call gets this treatment — a database
                # RuntimeError elsewhere is a real failure, not a
                # fallback.)
                if embedded_count:
                    fallback = (
                        "Embeddings are incomplete for this "
                        f"document ({embedded_count} of "
                        f"{len(searchable)} searchable chunks "
                        f"embedded; {embeddings.failure_label(exc)}), "
                        "so search may use keyword fallback for "
                        "the rest. Use Retry embeddings to "
                        "try again.")
                else:
                    fallback = (
                        "Embeddings could not be created for this "
                        f"document ({embeddings.failure_label(exc)}), "
                        "so search will use keyword fallback instead "
                        "of vector search. Use Retry embeddings to "
                        "try again.")
                repo.update_document_status(
                    document_id, "ready",
                    warning=(f"{warning} {fallback}"
                             if warning else fallback))
                return
            if len(vectors) != len(batch):
                raise ValueError(
                    "embedding count does not match chunk count")
            repo.set_chunk_embeddings(
                [(c["id"], vector) for c, vector in zip(batch, vectors)])
            embedded_count += len(batch)
    except Exception:
        logger.exception(
            "Background ingest failed for document %s", document_id)
        try:
            repo.update_document_status(
                document_id, "failed",
                error="This document could not be processed. Please "
                      "delete it and upload it again.",
                warning=warning)
        except Exception:
            # The status write itself failed (database down?): log
            # and leave the row "processing" for the stale sweep
            # rather than dying silently in the executor.
            logger.exception(
                "Could not mark document %s failed", document_id)
    else:
        try:
            repo.update_document_status(document_id, "ready",
                                        warning=warning)
        except Exception:
            logger.exception(
                "Could not mark document %s ready", document_id)


def _ingest_pages(repo, workspace: dict, filename: str,
                  pages: list[dict], extractor: str,
                  pages_needing_ocr: int = 0,
                  warning: str | None = None) -> dict:
    """Chunk, embed and store one document's pages.

    Shared by the upload and link-ingestion paths so both produce
    exactly the same document/chunk shapes — and therefore the
    same citations — downstream. Extraction and validation have
    already happened synchronously in the caller, so bad files are
    refused before any document exists.

    Embed at ingest time when an embeddings runtime is available,
    so vector search can run at question time. The embedded text
    carries the Subject > Document > Section context path; the
    stored chunk text stays the original wording for exact
    citations. Without a runtime, chunks are stored with no
    embedding and retrieval falls back to keyword mode (labelled).
    Parent chunks that have children are not embedded: their
    children represent them in search.

    A large document (more than ASYNC_INGEST_SEARCHABLE_THRESHOLD
    searchable chunks, embeddings available) is stored as
    "processing" with chunks unembedded and returned immediately;
    _finish_ingest embeds it in the background and flips it to
    "ready"/"failed". Its chunks stay invisible until ready."""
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

    parents_with_children = {c.get("parent_ref") for c in chunks
                             if c.get("parent_ref")}
    searchable = [c for c in chunks
                  if c.get("ref") not in parents_with_children]

    if chunks and embeddings.embeddings_available():
        if len(searchable) > ASYNC_INGEST_SEARCHABLE_THRESHOLD:
            document = repo.create_document(
                workspace["id"], filename, len(pages), chunks,
                extractor=extractor,
                pages_needing_ocr=pages_needing_ocr,
                status="processing", warning=warning)
            try:
                _submit_ingest(_finish_ingest, repo, document["id"],
                               workspace.get("name", ""), filename,
                               warning)
            except Exception:
                # The job could not even be scheduled; fail the
                # document now instead of leaving it processing
                # until the stale sweep notices.
                failed = repo.update_document_status(
                    document["id"], "failed",
                    error="This document could not be processed. "
                          "Please delete it and upload it again.",
                    warning=warning)
                return failed or document
            return document
        try:
            vectors = embeddings.embed_texts(
                [c.get("embedding_text") or c["text"] for c in searchable])
            for chunk, vector in zip(searchable, vectors):
                chunk["embedding"] = vector
        except RuntimeError as exc:
            fallback = (
                "Embeddings could not be created for this document "
                f"({embeddings.failure_label(exc)}), so search "
                "will use keyword fallback instead of vector "
                "search. Use Retry embeddings to try again.")
            warning = f"{warning} {fallback}" if warning else fallback

    return repo.create_document(
        workspace["id"], filename, len(pages), chunks,
        extractor=extractor, pages_needing_ocr=pages_needing_ocr,
        warning=warning)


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

_EMBEDDING_WARNING_RE = None


def _without_embedding_fallback(warning: str | None) -> str | None:
    """Drop a previous keyword-fallback sentence from a warning,
    keeping any other warning (truncation, OCR, ...) intact."""
    global _EMBEDDING_WARNING_RE
    if not warning:
        return None
    if _EMBEDDING_WARNING_RE is None:
        import re
        # Every format ever shipped: the original sentence with
        # no failure label, the labelled one, and the partial
        # "incomplete" one. Missing the original format is what
        # left a stale keyword-fallback warning on a fully
        # embedded document whose retry then 409'd.
        _EMBEDDING_WARNING_RE = re.compile(
            r"Embeddings (?:could not be created|are incomplete) "
            r"for this document(?: \([^)]*\))?, so search "
            r"(?:will|may) use keyword fallback (?:instead of "
            r"vector search|for the rest)\."
            r"(?: Use Retry embeddings to try again\.)?\s*")
    cleaned = _EMBEDDING_WARNING_RE.sub("", warning).strip()
    return cleaned or None


@router.post("/{document_id}/retry-embeddings")
async def retry_embeddings(document_id: str,
                           user_id: str | None = Depends(current_user_id)):
    """Re-embed a ready/failed document whose embeddings failed,
    without delete/re-upload. Owner-scoped; the document goes
    back to "processing" (chunks invisible) until the background
    job flips it ready, exactly like a large upload."""
    repo = get_repository()
    document = await run_in_threadpool(
        repo.get_document, document_id, owner_id=user_id)
    if not document:
        raise HTTPException(404, "Document not found")
    if document.get("status") == "processing":
        raise HTTPException(409, "This document is already processing")
    chunks = await run_in_threadpool(repo.get_document_chunks, document_id)
    parents_with_children = {c.get("parent_id") for c in chunks
                             if c.get("parent_id")}
    searchable = [c for c in chunks
                  if c.get("parent_id")
                  or c["id"] not in parents_with_children]
    if not searchable:
        raise HTTPException(
            409, "This document has no searchable text to embed")
    base_warning = _without_embedding_fallback(document.get("warning"))
    if all(c.get("embedding") for c in searchable):
        if base_warning == (document.get("warning") or None) \
                and document.get("status") == "ready":
            raise HTTPException(
                409, "This document already has embeddings")
        # Fully embedded but carrying a stale keyword-fallback
        # warning (or a failed status): self-heal instead of
        # 409ing forever. No runtime needed — nothing to embed.
        healed = await run_in_threadpool(
            repo.update_document_status, document_id, "ready",
            error=None, warning=base_warning,
            expected_status=document.get("status") or "ready")
        if not healed:
            raise HTTPException(
                409, "This document is already processing")
        return healed
    if not embeddings.embeddings_available():
        raise HTTPException(
            409, "No embeddings runtime is configured on this server")
    workspace = await run_in_threadpool(
        repo.get_workspace, document["workspace_id"], owner_id=user_id)
    claimed = await run_in_threadpool(
        repo.update_document_status, document_id, "processing",
        error=None, warning=base_warning,
        expected_status=document.get("status") or "ready")
    if not claimed:
        raise HTTPException(409, "This document is already processing")
    try:
        _submit_ingest(_finish_ingest, repo, document_id,
                       (workspace or {}).get("name", ""),
                       document["filename"], base_warning)
    except Exception:
        logger.exception(
            "Could not schedule embedding retry for document %s",
            document_id)
        restored = await run_in_threadpool(
            repo.update_document_status,
            document_id, document.get("status") or "ready",
            error=document.get("error"),
            warning=document.get("warning"))
        raise HTTPException(
            503, "Embedding retry could not be started; "
                 "please try again") from None
    return claimed


def _upload_photo(repo, workspace: dict, filename: str, data: bytes,
                  mime_type: str) -> dict:
    """A photo of a page of notes: one image, OCR'd into a 1-page
    document. When OCR is unavailable or cannot read the photo, the
    document is still created with zero chunks and an honest warning
    — exactly the pre-OCR scanned-page behaviour, never fake text."""
    if not ocr.ocr_available():
        return _ingest_pages(
            repo, workspace, filename, [{"page": 1, "text": ""}],
            "ocr_unavailable", pages_needing_ocr=1,
            warning="This photo could not be read: OCR needs a "
                    "vision-capable AI provider and none is configured "
                    "(a Gemini API key is required). The photo "
                    "contributed nothing to your notes.")
    text = ocr.transcribe_image(data, mime_type)
    if not text:
        return _ingest_pages(
            repo, workspace, filename, [{"page": 1, "text": ""}],
            ocr.EXTRACTOR_NAME, pages_needing_ocr=1,
            warning="OCR was attempted on this photo but could not "
                    "extract readable text from it, so it contributed "
                    "nothing to your notes. A clearer, straighter photo "
                    "with better lighting may work.")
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
    warnings = []
    if extracted.get("truncated"):
        warnings.append(
            "This file's text was longer than the extraction limit, "
            "so only the first part was added to your notes.")
    if not any(page["text"].strip() for page in extracted["pages"]):
        warnings.append(
            "No readable text was found in this file, so it "
            "contributed nothing to your notes.")
    return _ingest_pages(repo, workspace, filename,
                         extracted["pages"], extracted["extractor"],
                         warning=" ".join(warnings) or None)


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

    # The warning is computed before ingestion and stored on the
    # document, so it survives async processing and is still there
    # when the owner lists documents later — not just in this
    # response.
    warning = None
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
    document = _ingest_pages(repo, workspace, filename, pages, extractor,
                             pages_needing_ocr=pages_needing_ocr,
                             warning=warning)
    if ocr_info and ocr_info["ocr_pages"]:
        document = {**document, "ocr_pages": ocr_info["ocr_pages"]}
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
