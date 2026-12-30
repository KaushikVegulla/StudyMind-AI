# StudyMind AI — security notes

An honest checklist of what this deployment does and does not do.
Subjects belong to signed-in users (Supabase Auth). There is no
anonymous or shared subject content: a deployment that does not set
`SUPABASE_URL`, and any request without a verifiable token, sees no
workspace data at all and cannot create subjects. This document says
plainly where the remaining limits leave the security posture instead
of papering over them.

## In place

- **Row Level Security enabled** on every table in
  `supabase/schema.sql` (workspaces, documents, chunks, messages,
  generated_items, flashcards). No permissive policies are shipped;
  workspace ownership is enforced in the API layer (below), not by
  RLS policies.
- **Supabase Auth, verified in the API**: when `SUPABASE_URL` is
  set, the backend verifies `Authorization: Bearer` access tokens
  against the project's public JWKS (signature, expiry, issuer,
  `authenticated` audience) and scopes workspaces by the verified
  user id — workspaces a user creates are stamped `owner_id`, lists
  show only their own, and another user's workspace answers `404`
  on every route. No token, an invalid/expired token, or no
  `SUPABASE_URL` at all means anonymous: no workspace data is
  visible, subject creation is refused (`401`), and unowned rows
  from before accounts are visible to nobody. Omitting or
  invalidating a token never widens access.
- **CORS allowlist from the environment** (`CORS_ORIGINS`), not a
  wildcard: only the origins named there can call the API from a
  browser.
- **Upload validation** on `POST /api/documents/upload` (PDF,
  DOCX, PPTX, TXT, MD, JPG/PNG photos):
  - extension allowlist, with magic bytes / ZIP structure verified
    per kind — the extension alone is never trusted,
  - size capped by `MAX_UPLOAD_MB` (default 25 MB), enforced while
    streaming so an oversized body is refused with a clean `413`
    without buffering it whole,
  - Office ZIP parts size-checked before reading, extracted text
    capped, unparseable files rejected with a clean `400`.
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

- **Accounts must be configured for the app to be usable.** With
  `SUPABASE_URL` (backend) or the `VITE_SUPABASE_*` pair (frontend)
  unset, nobody can sign in, so the deployment is a sign-in shell
  with no subject data — safe, but not a working product. Verify
  sign-up/sign-in/create-subject on the live deployment after
  configuring it.
- **The backend's Postgres connection bypasses RLS by design.** The
  API connects with the database connection string (owner-level), so
  RLS policies do not constrain the backend itself; RLS currently
  protects only direct database access paths (e.g. Supabase client
  libraries with the anon key). Per-user isolation comes from the
  owner checks in the API described above.
- **Rate limiting is per-process, in-memory.** It resets on restart
  and does not coordinate across instances; the free tier runs one
  instance, which is the only topology it claims to cover.
- **No malware scanning of uploads.** Files are parsed (pypdf, or
  docling when installed; stdlib Office parsing; Gemini-vision OCR
  for photos and scanned pages, capped per document) but not
  antivirus-scanned. Treat uploads as untrusted input that is
  parsed, never executed.
- **Third-party providers see the material.** Chat and generation
  send retrieved chunk text to Gemini and/or Groq over HTTPS;
  embeddings, OCR and text-to-speech use Gemini when configured;
  accounts and data live in Supabase. Uploaded notes should be
  treated as visible to those providers — do not put sensitive
  personal data in a workspace you would not send to them.
