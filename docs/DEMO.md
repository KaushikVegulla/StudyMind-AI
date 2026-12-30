# StudyMind AI - Demo notes

There are no built-in, seeded or sample subjects. Every demo runs on a
real signed-in account with material the presenter uploaded themselves;
a signed-out visitor sees only the sign-in shell.

## Scripted live path (about five minutes)

1. **Warm the backend first.** Open
   `https://studymind-backend-9acr.onrender.com/health` a minute before
   presenting - the free tier sleeps when idle and the first request can
   take ~50 seconds. Expect `persistence: postgres`,
   `embeddings: gemini`. (Signed-out counts read 0/0/0; they are
   caller-scoped, not global.)
2. **Sign in** at https://studymind-ai-two.vercel.app. A brand-new
   account with zero subjects gets the four-step first-run tutorial over
   the real surfaces; an existing account goes straight to its own
   subjects.
3. **Create a subject** live (or open the pre-warmed one) - nothing is
   pre-filled for you.
4. **Upload one real document** (lecture PDF, DOCX/PPTX, or a photo of
   handwritten notes). Large documents ingest asynchronously: show the
   `processing` state, then `ready` with page/chunk counts. If embeddings
   fall back to keyword search, the document says so and offers Retry -
   that labelling is part of the demo, not a failure to hide.
5. **Ask a question the material covers.** The answer cites document,
   page and chunk for every claim; open a citation card and check it
   against the note.
6. **Ask something the material does not cover.** StudyMind refuses
   instead of inventing an answer - weak matches are refused before any
   LLM call.
7. **Generate a quiz** and attempt it: answers stay hidden until
   attempted, feedback is immediate, and the score is session-only
   (attempts are not saved, and the UI says so). Summary and flashcards
   render in their own views - no raw JSON anywhere.
8. **Progress** shows only stored data (due cards, counts, exam
   countdown if a date is set) - including honest zeroes.

Known live limits to state plainly if asked: YouTube link ingestion is
blocked from cloud IPs (web-page links work), free-tier quotas can push
answers into the labelled extractive fallback, and the evaluation
numbers in the README are a fixture pipeline sanity check, not accuracy
on real notes.

## Local run

Interactive use needs Supabase Auth configured (`SUPABASE_URL` on the
backend, `VITE_SUPABASE_URL` + `VITE_SUPABASE_ANON_KEY` on the frontend -
see `docs/DEPLOYMENT.md`); without it the app shows only the sign-in
shell and no subject data.

```bash
cd backend && pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000   # /health check
cd ../frontend && npm install && npm run dev  # http://localhost:5173
```

With no `DATABASE_URL` the backend uses the in-memory repository, and
with no LLM key it reports itself not configured / answers in labelled
extractive mode instead of faking fluency.

## Tests

```bash
python -m pytest backend/tests -q   # 316 passed, 2 skipped (30 Dec 2026)
cd frontend && npm test             # 36 passed
```
