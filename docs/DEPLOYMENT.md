# StudyMind AI - Deployment guide

**Render** runs the FastAPI backend, **Vercel** hosts the React frontend,
**Supabase** provides Postgres + pgvector and Auth. Subjects belong to
signed-in users, so a working deployment needs all three configured:
without Supabase Auth the app is only a sign-in shell with no subject
data (anonymous visitors see nothing and cannot create subjects).

## 1. Supabase (database + accounts)

1. Create a Supabase project named `studymind` (any region close to you,
   e.g. Mumbai `ap-south-1`).
2. Nothing to paste into the SQL editor: the backend applies
   `supabase/schema.sql` itself on first start when `DATABASE_URL` is set.
3. Note three values for the steps below:
   - the pooled Postgres connection string (Project Settings -> Database
     -> URI) for `DATABASE_URL`,
   - the project URL for `SUPABASE_URL` / `VITE_SUPABASE_URL`,
   - the publishable (anon) key for `VITE_SUPABASE_ANON_KEY` — never the
     secret/service key, which must not ship to the browser.
4. In Auth settings, decide whether email confirmation is required, and
   add the Vercel URL (step 3) to the allowed redirect/site URLs once it
   exists.

## 2. Backend on Render

The repo root has a `render.yaml` blueprint for a free web service named
`studymind-backend` (root directory `backend`, health check `/health`).

1. Render dashboard -> New -> Blueprint -> connect
   `KaushikVegulla/StudyMind-AI` -> Apply.
2. In the service's Environment tab, set:
   - `GEMINI_API_KEY` - the free Gemini key from Google AI Studio (LLM,
     hosted embeddings, OCR, TTS). Without it the backend still runs, in
     labelled extractive/keyword-fallback modes. `GROQ_API_KEY` is an
     optional second LLM provider.
   - `DATABASE_URL` - the pooled Supabase connection string from step 1.
     Without it data is in-memory and resets on restart/sleep.
   - `SUPABASE_URL` - the Supabase project URL; this is what lets the
     backend verify signed-in users' tokens. Without it nobody can use
     subjects.
   - `CORS_ORIGINS` - the Vercel URL from step 3, once it exists
     (comma-separated if there are several; entries are stripped and
     deduped, no wildcards are invented).
   - Optional tuning with clamped defaults: `DB_POOL_*`,
     `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_UPLOAD_PER_MINUTE`,
     `RATE_LIMIT_AUDIO_PER_MINUTE`, `GEMINI_EMBED_*` pacing,
     `MAX_UPLOAD_MB`, `OCR_PAGES_PER_DOCUMENT` (see `.env.example`).
3. Save - Render redeploys automatically. Open
   `https://<service>.onrender.com/health` - expect
   `{"status": "ok", "persistence": "postgres", "embeddings": "gemini",
   ...}` with caller-scoped counts. On the free plan the service sleeps
   when idle, so the first request after idle can take about a minute;
   the UI shows that cold-start state instead of failing silently.

## 3. Frontend on Vercel

1. Vercel dashboard -> Add New -> Project -> import
   `KaushikVegulla/StudyMind-AI`.
2. Set **Root Directory** to `frontend` (framework: Vite, detected
   automatically).
3. Environment variables:
   - `VITE_API_URL` = the Render backend URL from step 2 (no trailing
     slash),
   - `VITE_SUPABASE_URL` = the Supabase project URL,
   - `VITE_SUPABASE_ANON_KEY` = the publishable key.
   Without the `VITE_SUPABASE_*` pair the frontend shows only the
   sign-in shell.
4. Deploy. Then go back to Render and set `CORS_ORIGINS` to this Vercel
   URL, and add the URL to Supabase Auth's allowed URLs (step 1).

## 4. Verify the live loop

Before calling a deployment ready, walk the real path once on the live
site: sign up / sign in -> create a subject (the first-run tutorial
guides a new account) -> upload one real document -> wait for
`ready`/embeddings -> ask a question it covers (cited answer) -> ask one
it does not cover (refusal) -> generate a quiz and attempt it (answers
hidden until attempted). Also confirm a signed-out visit shows only the
sign-in shell and `GET /api/workspaces` returns `[]`.

## Notes

- Free Render services sleep after inactivity; the first hit after sleep
  is slow. That is expected, not a bug. Free-tier Gemini/Groq quotas can
  also be reached; embedding ingestion is paced and retryable, and
  fallback answers are labelled with their mode.
- The backend connects to Postgres through a bounded connection pool
  with prepared statements disabled (Supabase transaction pooler) - see
  `docs/SECURITY.md` for the rate-limit trust model, including why the
  anonymous IP bucket is weaker than the verified-user bucket.
- Never commit real keys. `.env` is gitignored; production secrets live
  only in the Render/Vercel dashboards.
