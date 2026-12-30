# StudyMind AI - Architecture

## Decision: website, not a native app

StudyMind is a web app (FastAPI + React), deployed on Render (backend) and Vercel (frontend) - the same pattern as ShieldNet. Students work with PDFs on a laptop; file upload, cited reading, and quiz review are desktop jobs. A live link is also what GitHub reviewers, internship panels, and hackathon judges can open. A PWA install option may come later from this same codebase. No Android/Kotlin/Flutter work is planned - RailX already covers Android in the portfolio.

## Flow

0. **Link ingest (Batch 4 Gap 1):** `POST /documents/from-link` accepts a web page or YouTube URL. `services/link_ingest.py` SSRF-validates the URL and every redirect hop (resolved addresses must be globally routable), extracts readable text with a stdlib HTML parser, or fetches the video's caption transcript via `youtube-transcript-api` grouped into ~1-minute segments. Both produce the same per-page shape as the PDF parser and flow through the shared `_ingest_pages` helper in the documents router, so chunks, embeddings and citations are identical in shape; the document filename carries `<title> (<source URL>)` so citations name the source.
1. **Ingest:** a PDF is uploaded to a subject workspace. Uploads are validated first (`.pdf` extension, `%PDF-` magic bytes, `MAX_UPLOAD_MB` size cap). `pdf_parser` extracts text per page — pypdf by default, or Docling when that package is importable (it is an optional local upgrade, deliberately not in `requirements.txt`: torch-scale dependencies do not fit the free tier). The document records which extractor ran. Pages with almost no extracted text are counted as `pages_needing_ocr` — scanned images. `services/ocr.py` then tries to read each such page's largest embedded image with Gemini vision (capped by `OCR_PAGES_PER_DOCUMENT`, default 10), and JPG/PNG photo uploads are OCR'd the same way into a 1-page document (extractor `ocr_gemini`). Pages OCR cannot read stay counted and are reported honestly on the upload response; their text is never invented. DOCX/PPTX/TXT/MD uploads are extracted by `services/office_parser.py` (stdlib `zipfile` + `xml.etree` only): Office files are validated by ZIP signature plus their defining internal parts, each ZIP part is size-checked from the central directory before it is read (`MAX_ZIP_ENTRY_BYTES`), total extracted text is capped (`MAX_EXTRACTED_TEXT_CHARS`, truncation is flagged and warned), a PPTX slide maps to one page and a DOCX/text file to a single page — all through the same `_ingest_pages` helper. `chunking` splits each page into ~800-character parent chunks that snap to sentence boundaries and never cross a page, and each parent also gets ~200-character child chunks. Every chunk keeps its document, page and section, and its embedded text is prepended with the `Subject > Document > Section` context path.
2. **Embed:** chunks are embedded at 384 dimensions and stored in Supabase pgvector (schema: `supabase/schema.sql`). The primary backend is hosted Gemini (`gemini-embedding-001` via `batchEmbedContents`, `outputDimensionality` 384, L2-normalised, `RETRIEVAL_DOCUMENT`/`RETRIEVAL_QUERY` task types) when `GEMINI_API_KEY` is set — local ONNX embedding OOM-killed the 512 MB free-tier instance on large documents. Without a key the local `BAAI/bge-small-en-v1.5` runtimes serve instead (a configured Gemini key never falls through to local — failure degrades that call to keyword retrieval rather than mixing vector spaces or loading ONNX): fastembed (ONNX, threads=1, batches of 8), then sentence-transformers; `/health` names the active embedder. Gemini and bge vectors are different spaces at the same dimension, so documents must be re-uploaded after switching backend. Questions on local bge get its instruction prefix; passages do not. Parent chunks that have children are not embedded — their children represent them in search. Large documents (more than 24 searchable chunks, embeddings available) ingest asynchronously: the upload returns immediately with status `processing`, a single background worker embeds the chunks in batches (100 hosted Gemini, 16 local) and flips the document to `ready` (or `failed` with a readable error); pending/failed chunks are invisible to chat, generation, counts, analytics and export until ready, and a document still processing after 20 minutes (process restarted mid-ingest) is marked failed when listed.
3. **Ask:** hybrid search — vector similarity and keyword ranking (`tsvector` on Postgres) each return a pool, fused with Reciprocal Rank Fusion and reranked by a local FlashRank cross-encoder when installed. With parent-child retrieval on (default; `PARENT_CHILD_RETRIEVAL=off` disables it), the pools keep child chunks only; a matched child contributes its parent's full text to the prompt while its citation still names the child's document, page and section. A refusal threshold drops weak matches with no LLM call. HyDE is an opt-in per-request toggle (default off): a short hypothetical answer is generated and embedded *instead of* the raw question for the vector pool; any HyDE failure falls back silently to normal retrieval. The LLM (Gemini or Groq free tier, behind `services/llm.py`) must answer using only the retrieved sources and cite the server-assigned labels `[S1]`, `[S2]` — it never generates document names or page numbers itself. If retrieval finds nothing relevant, the answer is "not in your material" - never a guess.
4. **Generate:** summaries, flashcards, and quizzes are generated from the same retrieved chunks, so they stay grounded in the student's own notes. Quizzes are validated item by item (4 distinct options, one correct answer, keyword grounding) with one regeneration retry before the labelled extractive fallback. Generated artifacts are cached per workspace/document/kind/count — repeat requests make no LLM call unless `force` is set.

## Scheduling (flashcard review)

Flashcards carry spaced-repetition state and a due/review queue (`GET /generate/flashcards/due`, `POST /generate/flashcards/review`). Two engines implement the same stored-state contract, selected by `SRS_ENGINE`:

- **FSRS** (`services/fsrs.py`, default) — FSRS-5 with the published default weights; tracks stability and difficulty per card, with retrievability on the FSRS forgetting curve.
- **SM-2** (`services/srs.py`) — the classic algorithm, kept unchanged.

API grades stay on the 0-5 scale; under FSRS they are mapped to Again/Hard/Good/Easy ratings (0-1 / 2-3 / 4 / 5).

## LLM quota armour

Free-tier quota is the scarcest resource, so `services/llm.py` wraps every provider call: retry with exponential backoff + jitter on HTTP 429/5xx, timeouts and transport errors (`LLM_MAX_ATTEMPTS`, default 3); a per-provider cooldown after consecutive failures (`LLM_COOLDOWN_THRESHOLD` / `LLM_COOLDOWN_SECONDS`) during which the provider is skipped; and a provider chain — configured provider, then the other, then the labelled extractive fallback. The generation cache (above) is the other half: most repeat clicks never reach the LLM at all.

## Security posture

Security headers on every response, CORS from an env allowlist, upload validation, and per-IP rate limiting (in-memory token bucket) on chat/generate. Postgres connections disable prepared statements (`prepare_threshold=None`) because Supabase's transaction pooler recycles server connections. The honest limits — no user auth yet, the backend connection bypasses RLS by design — are listed in `docs/SECURITY.md`.

## Evaluation

`backend/eval/` runs a 20-question golden set over two sample lecture fixtures through the real retrieval pipeline: Recall@5, citation correctness, plus context precision and citation coverage as offline proxy metrics (document-identity and keyword checks — not RAGAS). CI (`.github/workflows/ci.yml`) runs the backend tests, this harness with the offline fallback embedder (no model downloads), and the frontend build.

## Persistence

All data access goes through `backend/app/repositories/` — one interface, two backends:

- **Postgres + pgvector** (`postgres.py`) — used when `DATABASE_URL` points at a Supabase Postgres connection string. On first use it applies `supabase/schema.sql` idempotently, embeds chunks at ingest, and searches with the pgvector cosine operator `<=>` (a `match_chunks` SQL function is also in the schema). Verified live: a 384-dim cosine search on Supabase Postgres 17 ranked a near-identical vector at similarity 0.994 vs 0.110 for an unrelated one.
- **In-memory** (`memory.py`) — used when `DATABASE_URL` is unset, so the app and tests run anywhere with zero setup. It mirrors the same interface, including in-Python cosine search over stored embeddings.

Retrieval mode is labelled in chat responses (`retrieval: hybrid | vector | keyword`, with `+rerank` when FlashRank actually ran): if the local embedding model is not installed, retrieval falls back to keyword overlap instead of silently pretending to do vector search. Answer modes are likewise labelled (`extractive_scaffold`, `no_match`, later `llm`). Nothing is presented as LLM-generated or measured until it actually is.

To switch on real persistence: create a Supabase project, then set `DATABASE_URL` — no code change. (The project's own tables are never mixed into another app's database.)

## Components

- `backend/app/routers/` - workspaces, documents, chat, generate, analytics
- `backend/app/services/` - pdf_parser, chunking, embeddings, rag, llm, rerank, quiz_validation, srs (SM-2), fsrs, scheduling (engine selection), rate_limit, analytics (progress overview: totals, due count, UTC streak and 14-day latest-review activity — computed from stored flashcard state only; there is no review-event log and quiz attempts are not recorded, and the response labels both limits)
- `backend/app/repositories/` - base interface, memory backend, Postgres/pgvector backend
- `backend/eval/` - golden-set evaluation harness and results
- `frontend/src/` - sidebar of subject workspaces, chat panel with citation cards, material/generate panel
