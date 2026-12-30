# 🧠 StudyMind AI

### Your notes. Cited answers. Nothing invented.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-Frontend-61DAFB?style=for-the-badge&logo=react&logoColor=black)
![Supabase](https://img.shields.io/badge/Supabase-Postgres%20%2B%20pgvector-3FCF8E?style=for-the-badge&logo=supabase&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-213%20passing-success?style=for-the-badge)
![License](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)

A RAG-based study assistant built by **Vegulla Virendra Kaushik** —
BTech CSE (AI & ML), Semester 3, Centurion University (CUTM), Bhubaneswar.

Upload your lecture material into a subject workspace, ask questions, and get
answers **with citations to the exact document, page and chunk** they came
from — plus summaries, flashcards, quizzes, mind maps and audio overviews
generated only from your own material.

[🚀 Live App](https://studymind-ai-two.vercel.app) •
[📸 Screenshots](#-screenshots) •
[✨ Features](#-features) •
[📊 Evaluation](#-evaluation) •
[🛠️ Run It Locally](#️-run-it-locally) •
[🧪 Tests](#-tests)

---

## 🌐 Live App

**[studymind-ai-two.vercel.app](https://studymind-ai-two.vercel.app)** — the
working app, deployed from this repo (`main`): frontend on Vercel, FastAPI
backend on Render, data in Supabase Postgres. Subjects belong to
signed-in users: sign in, create your own subject, and upload your
material — there are no built-in subjects.

Backend health, checked live:
[`/health`](https://studymind-backend-9acr.onrender.com/health) returns
`persistence: postgres`, `embeddings: fastembed`, `llm_provider: gemini` —
the endpoint names the active embedder honestly instead of hiding a fallback.

*(Free-tier hosting: the first request after idle can take ~50 seconds while
the backend wakes up.)*

StudyMind is a **website**, not a native app — a live link is what reviewers,
panels and judges can actually open. The same codebase is also an installable
**PWA** (manifest + service worker), so it can sit on a phone or desktop home
screen and its shell opens offline.

---

## 🎯 The One Rule

Most "chat with your PDF" demos hallucinate. StudyMind's rule is simple:

> **No citation, no answer.** If the uploaded material does not contain the
> answer, StudyMind says so — weak matches are refused *before* any LLM call,
> and every citation label (`[S1]`, `[S2]`, …) is assigned by the server,
> never by the model.

The app has three tabs, one job each:

| Tab | What it does |
|-----|--------------|
| **Ask** | Questions answered only from the selected subject's material, with citation cards for every claim |
| **Material** | Upload files or links, then generate summaries, flashcards, quizzes, mind maps and audio overviews |
| **Progress** | Due cards, review activity, document/chunk counts and an exam countdown — computed only from stored data |

---

## 📸 Screenshots

All screenshots are from the **live app**, captured earlier on a
workspace holding exactly one real document: a photo of handwritten
notes (`72774_0_svnb.jpg`, OCR'd into 9 chunks). Subjects are now
created by each signed-in user, so these captures predate that
change and will be refreshed; the material and answers shown are
real, not staged.

### Ask — a cited answer from a handwritten page

![Ask tab: answer with citation cards from the handwritten Statistics page](docs/screenshots/ask-cited-answer.png)

The question — *"What is the formula for the Z score, and what are its mean
and standard deviation?"* — is answered from the handwritten page itself:
**Z = (X − mu) / sigma, mean 0, standard deviation 1**. Every citation card
under the answer names the source (`72774_0_svnb.jpg`, page 1, chunk 0/1) and
shows the exact OCR'd text used, so the answer can be checked against the
note in one glance.

This capture also shows the honesty labelling working as designed: it was
taken while the Gemini free tier was unreachable, so the UI prints
`mode: extractive_scaffold` — the answer is assembled from the cited chunks
and *labelled* as a fallback, never dressed up as an LLM answer. The same
question through the API returns `mode: llm` when Gemini responds. Answer
styles (Concise / Standard / Exam / Socratic tutor) and the optional HyDE
search toggle sit under the input.

### Material — one workspace, every way in

![Material tab: upload dropzone, link ingestion, the stored document and the generate actions](docs/screenshots/material-workspace.png)

The dropzone takes PDF, Word, PowerPoint, text and Markdown files — or a
photo of handwritten notes, read with Gemini-vision OCR. Below it, a web page
or YouTube link becomes a normal citable document through the same pipeline
(SSRF-guarded fetching; a video with no captions returns an honest error
instead of invented content).

The stored document shows its real shape — **1 page · 9 chunks** — and the
Generate rows build a summary, a spaced-repetition flashcard deck, a
validated quiz, a mind map, an audio overview, or open the review-due queue.
Generated items are saved and cached, not re-billed per click, and flashcards
export to Anki or as a Markdown study pack.

### Progress — only what is actually tracked

![Progress tab: due/reviewed/streak counters, document and chunk counts, weekly review chart and the exam-date picker](docs/screenshots/progress-panel.png)

Progress is computed only from stored flashcard state (each card's
`last_review_at`): **0 due now, 0 reviewed, 0-day streak, 1 document,
9 chunks, 0 flashcards** for this workspace — the real numbers, including
when they are zero. The panel says plainly underneath that individual review
events are not logged, so the weekly chart is a lower bound, and that quiz
attempts are never recorded, so **no quiz scores are shown** rather than
invented ones.

Set an exam date per subject and a countdown appears here. No date
set, no countdown. Nothing is inferred.

---

## ✨ Features

**Getting material in**

- Subject workspaces you create yourself, to organise your material
- PDF upload with per-page parsing, validated by size cap and magic bytes; scanned-image pages are detected and reported instead of silently producing nothing
- Handwritten-note photos (JPG/PNG) and scanned PDF pages read with Gemini-vision OCR (capped at 10 pages per document; pages it cannot read stay reported — OCR text is never invented)
- DOCX / PPTX / TXT / MD uploads through the same chunk-and-cite pipeline, parsed with the standard library only; a PPTX slide becomes one page so citations name the slide
- Link ingestion: a web page's readable text or a YouTube caption transcript becomes a citable document, with SSRF-guarded fetching

**Asking**

- Hybrid retrieval: vector similarity (pgvector) + keyword ranking (Postgres `tsvector`) fused with Reciprocal Rank Fusion, an optional local FlashRank rerank, and a refusal threshold
- Parent-child retrieval: small child chunks are matched for precision, the parent chunk gives the answer its context, citations still name the child's page
- Answer styles: concise / standard / exam / **socratic** (a grounded hint plus a guiding question instead of the direct answer, unless you explicitly ask to be told)
- Optional HyDE search (off by default): a hypothetical answer is embedded instead of the raw question

**Generating & reviewing**

- Summaries, flashcards and quizzes generated only from the uploaded material — quizzes are validated (4 distinct options, exactly one correct, keyword-grounded; one retry, then an honestly labelled extractive scaffold)
- Mind maps as a validated JSON tree (max 3 levels, 6 children per node), rendered as a collapsible list
- Audio overview: a speech-sanitised narration script, read aloud in the browser or synthesised on demand with Gemini TTS into a downloadable WAV (the audio itself is never stored; a TTS failure returns an honest 503)
- Flashcards with spaced repetition — FSRS scheduling by default (SM-2 via `SRS_ENGINE=sm2`) — plus a due-cards review queue
- Exports: Anki TSV, a Markdown study pack, and the audio overview WAV

**Platform**

- Progress analytics and a light exam planner, computed only from stored data (see Screenshots)
- LLM quota armour: retry with exponential backoff, per-provider cooldown, Gemini → Groq → labelled extractive fallback
- Security headers and per-IP rate limiting on chat/generate (see `docs/SECURITY.md`, including what is *not* in place)
- Installable PWA: the app shell is cached for instant/offline opens; `/api/*` responses are never cached, so study data is never served stale
- Optional accounts (Supabase Auth, off by default): sign up/in, workspaces stamped with their owner's id and private to them, subjects syncing across devices — see [Accounts & sync](#-accounts--sync-optional)

---

## 📊 Evaluation

`backend/eval/` runs a 20-question golden set over two sample lecture
fixtures (Data Structures, Database Systems) through the real pipeline:

| Metric | Result | Note |
|--------|--------|------|
| Recall@5 | **1.00** | 20/20 questions retrieved the expected document in the top 5 |
| Citation correctness | **0.90** | 18/20 top citations pointed at the expected document |
| Context precision | 0.68 | Offline proxy (document-identity check) — explicitly **not** a RAGAS score |
| Citation coverage | 0.90 | Offline proxy — explicitly **not** a RAGAS score |

These are **fixture numbers**: pipeline sanity checks on sample texts, not
accuracy on real student notes, and the README does not present them as
anything else. The harness runs in CI in offline mode (hashing fallback
embedder, no model download, no API keys).

One retrieval check was verified directly on Supabase Postgres 17: a
near-match chunk scores **0.994** cosine similarity against its own text vs
**0.110** for an unrelated chunk, with 384-dim bge-small vectors.

---

## 🧠 How It Works

```
 upload (PDF / DOCX / PPTX / TXT / MD / photo / link)
   │
   ▼
 extract text by page ── scanned pages & photos → Gemini-vision OCR
   │
   ▼
 chunk per page (sentence-snapped, section-aware)
   │   child chunks (~200 chars) link to their parent chunk
   ▼
 embed: Gemini gemini-embedding-001 hosted (384-dim), bge-small local fallback
   │
   ▼
 Supabase Postgres + pgvector  ◄── question
   │                                │
   │                    hybrid search: vector + keyword,
   │                    RRF fusion, optional rerank,
   │                    refusal threshold (weak match → no LLM call)
   ▼                                │
 answer with server-assigned [S#] citations ◄── Gemini → Groq → labelled extractive
   │
   ▼
 generate (cached): summary · flashcards · quiz · mind map · audio overview
```

Three design decisions worth knowing:

- **Citations are assigned by code, never by the model.** The server labels
  the retrieved chunks `[S1]`, `[S2]`, … and the prompt may only cite those
  labels — the LLM cannot invent a source.
- **Refusal beats guessing.** Below the similarity threshold the request is
  refused with no LLM call at all, instead of answering from unrelated notes.
- **Fallbacks are labelled, not hidden.** Every answer and generated item
  carries its mode (`llm` or `extractive_scaffold`), and `/health` names the
  active embedder — if a provider is down, the app degrades visibly.

---

## 🗂️ Project Layout

```
.
├── README.md                  — this file
├── backend/
│   ├── app/
│   │   ├── main.py            — FastAPI app, /health, security headers, rate limiting
│   │   ├── routers/           — workspaces, documents, chat, generate, analytics, export
│   │   ├── services/          — rag, chunking, embeddings, llm, ocr, office_parser,
│   │   │                        link_ingest, fsrs/srs scheduling, quiz_validation, auth
│   │   └── repositories/      — Postgres (pgvector) + in-memory, one interface
│   ├── eval/                  — golden-set harness, fixtures, results.json
│   ├── tests/                 — 236 tests (see Tests)
│   └── requirements.txt
├── frontend/                  — React + Vite app (Ask / Material / Progress tabs, PWA)
│   ├── public/                — manifest, service worker, icons
│   └── src/components/        — ChatPanel, GeneratePanel, ProgressPanel, …
├── supabase/schema.sql        — pgvector schema (workspaces, documents, chunks, …)
├── docs/                      — ARCHITECTURE, DEMO, DEPLOYMENT, SECURITY
│   └── screenshots/           — the screenshots above, from the live app
└── render.yaml                — backend deploy config (frontend deploys on Vercel)
```

---

## 🛠️ Run It Locally

**Backend** (Python 3.12):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# health check: http://localhost:8000/health
```

**Frontend:**

```bash
cd frontend
npm install
npm run dev
# app: http://localhost:5173 (proxies /api to the backend)
```

Copy `.env.example` to `.env`. Subjects belong to a signed-in account, so
interactive use needs Supabase Auth configured (`SUPABASE_URL` on the
backend, `VITE_SUPABASE_URL` + `VITE_SUPABASE_ANON_KEY` on the frontend);
without it the app shows only the sign-in shell and no subject data. With
no `DATABASE_URL` the backend uses the in-memory repository, and the LLM
layer reports itself as not configured instead of faking answers. Set
`DATABASE_URL` to a Supabase Postgres connection string and the backend applies
`supabase/schema.sql` itself on first run and switches to pgvector storage
and search — no code change.

---

## 🧪 Tests

```bash
pip install -r backend/requirements.txt pytest
python -m pytest backend/tests -q   # 237 passed, 2 skipped
```

CI (`.github/workflows/ci.yml`) runs the backend suite, the eval harness in
offline mode, and the frontend build on every push and pull request — green
on `main`. One Postgres round-trip test runs only when `TEST_DATABASE_URL`
is set and is skipped without it. LLM tests use mock transports with
injected clocks, so the suite never actually sleeps or spends quota.

---

## 👤 Accounts & Sync

Accounts are **off by default** and switch on by configuration alone — the
anonymous app is unchanged when they are off.

- **Backend:** set `SUPABASE_URL`. Any `Authorization: Bearer <token>` is
  verified against the project's public JWKS with PyJWT; a verified token
  stamps created workspaces with the owner's id, lists show only the
  user's own workspaces, and another user's workspace answers 404 on
  every route. No token — or an invalid one — means anonymous: no
  workspace data is visible and subject creation is refused (401).
- **Frontend:** build with `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`
  (the project's *publishable* key — the secret key must never be used
  client-side) and a sign-in control appears. Sessions live in
  `localStorage` and refresh from the refresh token; the backend verifies
  the JWT itself, so the frontend is never trusted on its own.
- **Sync:** there is deliberately no sync engine. All study data already
  lives server-side in Supabase Postgres, scoped by owner — sign in on any
  device and the same subjects, documents and flashcards are simply there.

---

## 🔒 Honesty Rules (non-negotiable)

- **No citation, no answer.** Weak matches are refused before any LLM call.
- **No invented numbers.** Every figure in this README is measured, computed
  from stored data, or labelled as a fixture/proxy result.
- **No hidden fallbacks.** Answers carry their mode; `/health` names the
  active embedder; OCR and link-ingestion failures surface as honest
  warnings or errors, never fabricated content.
- **No fake tracking.** Progress shows only what is stored — quiz attempts
  are not recorded, so no quiz scores are shown.

---

## 🚧 Known Limits & Roadmap

- **YouTube ingestion is blocked from cloud IPs.** The code path is built
  and test-proven, but YouTube refuses transcript fetches from the hosted
  backend's IP range, so a YouTube link returns a clean, honest error on
  the live deployment. Web-page links work live.
- **Accounts activation:** the full loop (email confirmation → sign-in →
  owner-stamped workspace) still needs a sign-up with a real, reachable
  email — the one test account created during development can never
  confirm, so it can never sign in.
- **OCR quality** varies with photo quality, and Gemini's free-tier vision
  quota is shared with chat.
- **Roadmap:** workspace sharing/invitations (accounts and per-owner
  workspaces exist; invitations do not yet), and a usability pass with
  5–8 students from the redesign study.

---

**StudyMind AI** · Built by Vegulla Virendra Kaushik · CUTM Bhubaneswar ·
MIT License — see `LICENSE`.
