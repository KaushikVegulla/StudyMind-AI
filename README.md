# 🧠 StudyMind AI

### Your notes. Cited answers. Labelled fallbacks.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-Frontend-61DAFB?style=for-the-badge&logo=react&logoColor=black)
![Supabase](https://img.shields.io/badge/Supabase-Postgres%20%2B%20pgvector-3FCF8E?style=for-the-badge&logo=supabase&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-352%20passing-success?style=for-the-badge)
![License](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)

A RAG-based study assistant built by **Vegulla Virendra Kaushik** —
BTech CSE (AI & ML), Semester 4, Centurion University (CUTM), Bhubaneswar.

Upload your lecture material into a subject workspace, ask questions, and get
answers **with citation cards naming the exact document and page, with the source excerpt** they came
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

Backend health, checked live on 30 December 2026:
[`/health`](https://studymind-backend-9acr.onrender.com/health) returns
`persistence: postgres`, `embeddings: gemini`, `llm_provider: gemini`, and
caller-scoped counts (0/0/0 for a signed-out visitor) — the endpoint names
the active embedder honestly instead of hiding a fallback. Anonymous
`GET /api/workspaces` returns `[]`: signed-out visitors see no subject data.

*(Free-tier hosting: the first request after idle can take ~50 seconds while
the backend wakes up, and Gemini/Groq free-tier quotas can still be reached.
The UI surfaces cold-start, retry and quota states, and any fallback answer
is labelled with its mode instead of failing silently.)*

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
under the answer names the source (`72774_0_svnb.jpg`, page 1) and
shows the exact OCR'd excerpt used, so the answer can be checked against the
note in one glance.

This capture also shows the honesty labelling working as designed: it was
taken while the Gemini free tier was unreachable, so the UI prints
`mode: extractive_scaffold` — the answer is assembled from the cited chunks
and *labelled* as a fallback, never dressed up as an LLM answer. The same
question through the API returns `mode: llm` when Gemini responds. Answer
styles (Concise / Standard / Exam / Socratic tutor) and the optional Deep search (HyDE)
toggle sit under the input.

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
attempts are never recorded, so **no stored quiz scores are shown** here
(the quiz view's score is session-only).

Set an exam date per subject and a countdown appears here. No date
set, no countdown. Nothing is inferred.

---

## ✨ Features

**Getting material in**

- Subject workspaces you create yourself (rename/delete included), to organise your material — a first-run tutorial walks a signed-in user with no subjects through creating one and adding real material; there are no built-in or sample subjects
- PDF upload with per-page parsing, validated by size cap and magic bytes; scanned-image pages are detected and reported instead of silently producing nothing
- Handwritten-note photos (JPG/PNG) and scanned PDF pages read with Gemini-vision OCR (capped at 10 pages per document; pages it cannot read stay reported — OCR text is never invented)
- DOCX / PPTX / TXT / MD uploads through the same chunk-and-cite pipeline, parsed with the standard library only; a PPTX slide becomes one page so citations name the slide
- Link ingestion: a web page's readable text or a YouTube caption transcript becomes a citable document, with SSRF-guarded fetching

**Asking**

- Hybrid retrieval: vector similarity (pgvector) + keyword ranking (Postgres `tsvector`) fused with Reciprocal Rank Fusion, an optional local FlashRank rerank, and a refusal threshold
- Parent-child retrieval: small child chunks are matched for precision, the parent chunk gives the answer its context, citations still name the child's page
- Answer styles: concise / standard / exam / **socratic** (a grounded hint plus a guiding question instead of the direct answer, unless you explicitly ask to be told)
- Optional Deep search (HyDE, off by default): a hypothetical answer is embedded instead of the raw question

**Generating & reviewing**

- Summaries, flashcards and quizzes generated only from the uploaded material and shown in real reading/flip/quiz views (never raw JSON) — quizzes are validated (4 distinct options, exactly one correct, keyword-grounded; one retry, then an honestly labelled extractive scaffold), answers stay hidden until attempted, and the score is session-only because attempts are not saved
- Mind maps as a validated JSON tree (max 3 levels, 6 children per node), rendered as a collapsible list
- Audio overview: a speech-sanitised narration script, read aloud in the browser or synthesised on demand with Gemini TTS into a downloadable WAV (the audio itself is never stored; a TTS failure returns an honest 503)
- Flashcards with spaced repetition — FSRS scheduling by default (SM-2 via `SRS_ENGINE=sm2`) — plus a due-cards review queue
- Exports: Anki TSV, a Markdown study pack, and the audio overview WAV

**Platform**

- Progress analytics and a light exam planner, computed only from stored data (see Screenshots)
- LLM quota armour: retry with exponential backoff, per-provider cooldown, Gemini → Groq → labelled extractive fallback
- Security headers and rate limiting keyed on the verified signed-in user (anonymous IP bucket as a weaker brake) on chat/generate/upload/audio (see `docs/SECURITY.md`, including what is *not* in place)
- Privacy, plainly: retrieved chunk text is sent to the configured LLM provider (Gemini and/or Groq), embeddings and OCR/TTS use Gemini when configured, and data is stored in Supabase Postgres — notes are processed by third-party APIs, not kept on college infrastructure
- Installable PWA: the app shell is cached for instant/offline opens; `/api/*` responses are never cached, so study data is never served stale
- Accounts (Supabase Auth): sign up/in, workspaces stamped with their owner's id and private to them, subjects syncing across devices; signed-out visitors get only the sign-in shell — see [Accounts & sync](#-accounts--sync)

---

## 📊 Evaluation — fixture sanity check only

**Read this first:** the numbers below are a pipeline sanity check, not
accuracy on real student notes, and they are not a headline result.
`backend/eval/` runs a 20-question golden set over two sample lecture
fixtures (Data Structures, Database Systems) through the retrieval
pipeline, offline, with the hashing fallback embedder and the in-memory
repository:

| Metric | Result | Note |
|--------|--------|------|
| Recall@5 | **1.00** | 20/20 questions retrieved the expected document in the top 5 |
| Citation correctness | **0.90** | 18/20 top citations pointed at the expected document |
| Context precision | 0.68 | Offline proxy (document-identity check) — explicitly **not** a RAGAS score |
| Citation coverage | 0.90 | Offline proxy — explicitly **not** a RAGAS score |

These are **fixture numbers** on sample texts: no real handwritten notes,
no hosted embedder, no Postgres, and no LLM faithfulness check. Accuracy
on a student's own notes is not measured by this harness. The harness runs
in CI in offline mode (hashing fallback embedder, no model download, no
API keys) so a retrieval regression fails the build.

One retrieval check was verified directly on Supabase Postgres 17: a
near-match chunk scores **0.994** cosine similarity against its own text vs
**0.110** for an unrelated chunk, with 384-dim bge-small vectors. That is a
vector-search sanity check, not an accuracy claim either.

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
  labels — the model is never the source of a citation label, document name or page number.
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
│   ├── tests/                 — backend tests (see Tests)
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
python -m pytest backend/tests -q   # 316 passed, 2 skipped (30 Dec 2026)
cd frontend && npm test             # 36 passed
npm run build                       # production build
```

CI (`.github/workflows/ci.yml`) runs the backend suite, the eval harness in
offline mode and the frontend build on every push and pull request; the
frontend tests above are a local check, not a CI step. Two Postgres tests
run only when `TEST_DATABASE_URL` is set and are skipped without it, so
live-Postgres execution is not covered by the default run. LLM tests use mock transports
with injected clocks, so the suite never actually sleeps or spends quota.

---

## 👤 Accounts & Sync

Subjects belong to signed-in users. There is no anonymous or shared
subject content: with accounts unconfigured, or with no/invalid token, the
app shows only the sign-in shell, workspace lists are empty, and subject
creation is refused (401). Unowned rows from before accounts are visible
to nobody.

- **Backend:** set `SUPABASE_URL`. Any `Authorization: Bearer <token>` is
  verified against the project's public JWKS with PyJWT; a verified token
  stamps created workspaces with the owner's id, lists show only the
  user's own workspaces, and another user's workspace answers 404 on
  every route. No token — or an invalid one — means anonymous: no
  workspace data is visible and subject creation is refused (401).
- **Frontend:** build with `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`
  (the project's *publishable* key — the secret key must never be used
  client-side) and the sign-in shell appears instantly for signed-out
  visitors, with no workspace fetch and no loading state. Sessions live in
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
  are not recorded, so no stored quiz scores are shown; the quiz view's
  score is labelled session-only.

---

## 🚧 Known Limits & Roadmap

- **YouTube ingestion is blocked from cloud IPs.** The code path is built
  and test-proven, but YouTube refuses transcript fetches from the hosted
  backend's IP range, so a YouTube link returns a clean, honest error on
  the live deployment. Web-page links work live.
- **Email confirmation** depends on the Supabase project's Auth settings;
  a deployment should verify sign-up → confirm (if enabled) → sign-in →
  create subject on the live site before relying on it.
- **OCR quality** varies with photo quality, and Gemini's free-tier vision
  quota is shared with chat.
- **Roadmap:** workspace sharing/invitations (accounts and per-owner
  workspaces exist; invitations do not yet), a real-notes evaluation set,
  refreshed screenshots from a current owned subject, and a usability pass
  with 5–8 students from the redesign study.

---

**StudyMind AI** · Built by Vegulla Virendra Kaushik · CUTM Bhubaneswar ·
MIT License — see `LICENSE`.
