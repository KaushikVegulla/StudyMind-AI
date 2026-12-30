# StudyMind AI — security notes

An honest checklist of what this deployment does and does not do.
Accounts (Supabase Auth) exist but are **opt-in per deployment**
and off by default: a deployment that does not set `SUPABASE_URL`
is a single-user demo with no authentication, and this document
says plainly where that leaves the security posture instead of
papering over it.

## In place

- **Row Level Security enabled** on every table in
  `supabase/schema.sql` (workspaces, documents, chunks, messages,
  generated_items, flashcards). No permissive policies are shipped;
  workspace ownership is enforced in the API layer (below), not by
  RLS policies.
- **Optional Supabase Auth, verified in the API**: when
  `SUPABASE_URL` is set, the backend verifies `Authorization:
  Bearer` access tokens against the project's public JWKS
  (signature, expiry, issuer, `authenticated` audience) and scopes
  workspaces by the verified user id — workspaces a user creates
  are stamped `owner_id`, and another user's workspace answers
  `404` to them on every route. Invalid or expired tokens are
  treated as anonymous, never as errors.
- **CORS allowlist from the environment** (`CORS_ORIGINS`), not a
  wildcard: only the origins named there can call the API from a
  browser.
- **Upload validation** on `POST /api/documents/upload`:
  - `.pdf` extension required,
  - PDF magic bytes (`%PDF-`) verified — the extension alone is
    never trusted,
  - size capped by `MAX_UPLOAD_MB` (default 25 MB) with a clean
    `413` response,
  - unparseable files rejected with a clean `400`.
- **Security headers** on every API response:
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, and a restrictive
  `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`
  (the API serves JSON only).
- **Rate limiting** on chat, generate, document upload/link/
  retry-embeddings and audio export (in-memory token buckets per
  endpoint group, `RATE_LIMIT_PER_MINUTE`, default 60, with
  `RATE_LIMIT_UPLOAD_PER_MINUTE` / `RATE_LIMIT_AUDIO_PER_MINUTE`
  overrides), returning `429` with `Retry-After`. Buckets key on
  the **verified** signed-in user's id (JWT `sub`, checked
  against the cached Supabase JWKS) when a valid Bearer token is
  present — token refresh keeps the same bucket, and forged or
  rotating `Authorization` headers fall back to the client-IP
  bucket instead of minting fresh per-token buckets. This
  verified-user bucket is the primary defence for the shared
  free-tier LLM/embedding/TTS quota. The anonymous IP bucket is
  weaker: behind Render's proxy, uvicorn `--proxy-headers
  --forwarded-allow-ips='*'` (render.yaml) trusts every hop, so
  it takes the **leftmost** `X-Forwarded-For` entry as the client
  IP. Proxies append to that header rather than replacing it, so
  a client-supplied entry survives and an anonymous caller can
  rotate it to evade the IP bucket. Render does not publish a
  stable proxy address range or an overwritten client-IP header
  this deployment can pin `--forwarded-allow-ips` to, so the IP
  bucket is a noisy-neighbour brake, not a security boundary;
  signed-in quota protection does not depend on it. Do not reuse
  those flags where clients can reach uvicorn directly.
- **Secrets only from the environment**: `GEMINI_API_KEY`,
  `GROQ_API_KEY` and `DATABASE_URL` are read from env vars, never
  logged, never returned in responses, and never committed (see
  `.env.example` for the full list).
- **Prepared statements disabled** on Postgres pool connections
  (`prepare_threshold=None`): Supabase's transaction pooler recycles
  server connections, which otherwise breaks psycopg prepared
  statements (`DuplicatePreparedStatement`). Connections come from
  a bounded, health-checked pool (`DB_POOL_*`, clamped), so a
  dropped connection is replaced instead of bricking the API.
- **Grounded answers**: chat answers are built only from retrieved
  chunks, citations are assigned by server code (never by the LLM),
  and weak matches are refused instead of answered from unrelated
  material — a prompt-injection and hallucination control, not just
  a quality feature.

## Not in place yet — read before sharing a deployment

- **Authentication is opt-in, and anonymous access stays open.**
  With `SUPABASE_URL` unset, anyone who can reach the API can
  create workspaces, upload PDFs and read generated content. Even
  with it set, requests *without* a token keep the anonymous
  behaviour by design (legacy unowned workspaces stay shared), so
  turning accounts on does not retroactively lock down a public
  deployment — it gives signed-in users private workspaces of
  their own.
- **The backend's Postgres connection bypasses RLS by design.** The
  API connects with the database connection string (owner-level), so
  RLS policies do not constrain the backend itself; RLS currently
  protects only direct database access paths (e.g. Supabase client
  libraries with the anon key). Per-user isolation comes from the
  owner checks in the API described above.
- **Rate limiting is per-process, in-memory.** It resets on restart
  and does not coordinate across instances; the free tier runs one
  instance, which is the only topology it claims to cover.
- **No OCR and no malware scanning of uploads.** Uploaded PDFs are
  parsed for text (pypdf, or docling when installed) but not scanned;
  scanned-image pages are detected and reported
  (`pages_needing_ocr`), not processed.
- **LLM providers see the prompts.** Chat and generation send the
  retrieved chunk text to Gemini/Groq over HTTPS. Uploaded material
  should be treated as visible to those providers.
