import { getAccessToken } from "./auth.js";
import {
  ApiError,
  fetchWithTimeout,
  normalizeErrorDetail,
  parseErrorBody,
  readableErrorMessage,
} from "./apiErrors.js";

// Re-exported so components (and node tests) can normalize errors
// without reaching into apiErrors.js directly.
export { ApiError, normalizeErrorDetail, parseErrorBody, readableErrorMessage };

// import.meta.env exists under Vite; the guard keeps this module
// importable from plain node --test, where it is undefined.
const API = (import.meta.env && import.meta.env.VITE_API_URL) || "";

// Deadlines per call kind. Plain reads/writes get 65s — the
// free-tier backend cold start alone can take ~50s, so a shorter
// deadline would fail the first load of the day. Uploads and
// link ingestion parse and embed a whole document, so 90s. Chat
// answers and generation wait on an LLM, which regularly takes
// longer than a normal request — 120s before giving up. The
// audio-overview export additionally synthesizes speech, so its
// download gets 180s. (Previously nothing timed out at all and a
// hung request left the UI waiting forever.)
const TIMEOUT_MS = {
  default: 65_000,
  upload: 90_000,
  llm: 120_000,
  audioExport: 180_000,
  export: 60_000,
};

// When the user is signed in, every API call carries their
// Supabase access token; the backend verifies it and scopes
// workspaces by owner. Signed out, no workspace data is visible.
async function authHeaders(extra = {}) {
  const token = await getAccessToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

// The one fetch path for every API call. Checks r.ok, turns any
// error body (FastAPI detail string/array/object, plain text, or a
// proxy's HTML error page) into a readable ApiError carrying the
// status, applies a deadline, and parses the success body as JSON
// (or returns the raw response for blob downloads / 204s).
// Success shapes are exactly what the backend sent — callers keep
// receiving the same objects as before.
async function apiFetch(path, {
  method = "GET",
  json,
  form,
  timeoutMs = TIMEOUT_MS.default,
  fallback = "Request failed",
  responseType = "json",
  cache,
} = {}) {
  const headers = await authHeaders(
    json !== undefined ? { "Content-Type": "application/json" } : {});
  let r;
  try {
    r = await fetchWithTimeout(fetch, `${API}${path}`, {
      method,
      headers,
      ...(cache ? { cache } : {}),
      body: form !== undefined ? form
        : json !== undefined ? JSON.stringify(json)
        : undefined,
    }, timeoutMs);
  } catch (err) {
    if (err instanceof ApiError) throw err; // timeout, already readable
    throw new ApiError(
      "Could not reach the server — check your connection and try again.", 0);
  }
  if (!r.ok) {
    const bodyText = await r.text().catch(() => "");
    throw new ApiError(
      parseErrorBody(bodyText, { status: r.status, fallback }), r.status);
  }
  if (responseType === "none" || r.status === 204) return undefined;
  if (responseType === "blob") return r;
  const text = await r.text();
  if (!text.trim()) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError(
      `The server returned an unexpected response (${r.status}). Please try again.`,
      r.status);
  }
}

export function getWorkspaces({ timeoutMs } = {}) {
  return apiFetch("/api/workspaces", {
    fallback: "Could not load your subjects",
    ...(timeoutMs ? { timeoutMs } : {}),
  });
}

// Create a subject owned by the signed-in user. The backend
// refuses anonymous creation (401); that error is surfaced to
// the caller, never treated as success.
export function createWorkspace(name, description = "") {
  return apiFetch("/api/workspaces", {
    method: "POST",
    json: { name, description },
    fallback: "Subject creation failed",
  });
}

// Partial workspace update (rename, description, exam date). The
// patch carries only the fields to change; exam_date: null clears
// the date. Returns the updated workspace.
export function updateWorkspace(workspaceId, patch) {
  return apiFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}`, {
    method: "PATCH",
    json: patch,
    fallback: "Workspace update failed",
  });
}

// Delete a subject and everything in it (owner-scoped server-side).
export function deleteWorkspace(workspaceId) {
  return apiFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}`, {
    method: "DELETE",
    fallback: "Could not delete the subject",
  });
}

export function askQuestion(question, workspaceId, style = "standard", hyde = false) {
  return apiFetch("/api/chat/ask", {
    method: "POST",
    json: { question, workspace_id: workspaceId, style, hyde },
    timeoutMs: TIMEOUT_MS.llm,
    fallback: "Could not get an answer",
  });
}

export function getDueFlashcards(workspaceId) {
  return apiFetch(
    `/api/generate/flashcards/due?workspace_id=${encodeURIComponent(workspaceId)}`,
    { fallback: "Could not load due flashcards" });
}

export function reviewFlashcard(flashcardId, grade) {
  return apiFetch("/api/generate/flashcards/review", {
    method: "POST",
    json: { flashcard_id: flashcardId, grade },
    fallback: "Could not save that review",
  });
}

export function uploadPdf(workspaceId, file) {
  const form = new FormData();
  form.append("file", file);
  return apiFetch(
    `/api/documents/upload?workspace_id=${encodeURIComponent(workspaceId)}`,
    { method: "POST", form, timeoutMs: TIMEOUT_MS.upload, fallback: "Upload failed" });
}

// count is the user's explicit choice from the UI selector;
// it is always sent, never assumed here. force bypasses the
// backend generation cache ("New questions" must not return the
// cached quiz); ordinary generation stays cache-first to save
// free-tier LLM quota.
export function generateBody(workspaceId, count, { force = false } = {}) {
  return { workspace_id: workspaceId, count, force: Boolean(force) };
}

export function generate(kind, workspaceId, count, options) {
  return apiFetch(`/api/generate/${encodeURIComponent(kind)}`, {
    method: "POST",
    json: generateBody(workspaceId, count, options),
    timeoutMs: TIMEOUT_MS.llm,
    fallback: "Generation failed",
  });
}

// App (app-bar exam line / due badge) and the always-mounted
// ProgressPanel both fetch the overview for the active workspace
// on the same triggers, so concurrent calls for one workspace
// share a single in-flight request instead of hitting the
// backend twice. The entry clears when the request settles, so
// the next trigger always fetches fresh data.
const analyticsInFlight = new Map();

export function getAnalytics(workspaceId) {
  const key = String(workspaceId);
  const pending = analyticsInFlight.get(key);
  if (pending) return pending;
  const request = apiFetch(
    `/api/analytics/overview?workspace_id=${encodeURIComponent(workspaceId)}`,
    { fallback: "Progress is unavailable right now" });
  analyticsInFlight.set(key, request);
  const clear = () => {
    if (analyticsInFlight.get(key) === request) analyticsInFlight.delete(key);
  };
  request.then(clear, clear);
  return request;
}

// File downloads go through fetch (not a bare <a href>) so the
// Authorization header above still applies when accounts are on;
// the blob is then handed to a temporary anchor to save the file.
// A failed export throws a readable ApiError instead of saving the
// error body as the downloaded file.
export async function downloadExport(path, fallbackName, timeoutMs = TIMEOUT_MS.export) {
  const r = await apiFetch(path, {
    responseType: "blob",
    timeoutMs,
    fallback: "Export failed",
  });
  const disposition = r.headers.get("Content-Disposition") || "";
  const name = disposition.match(/filename="([^"]+)"/)?.[1] || fallbackName;
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  // Revoke after the click has had a chance to start the download;
  // revoking synchronously can cancel it in some browsers.
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function exportFlashcards(workspaceId) {
  return downloadExport(
    `/api/export/flashcards?workspace_id=${encodeURIComponent(workspaceId)}`,
    "studymind-flashcards.txt");
}

export function exportStudyPack(workspaceId) {
  return downloadExport(
    `/api/export/study-pack?workspace_id=${encodeURIComponent(workspaceId)}`,
    "studymind-study-pack.md");
}

export function exportAudioOverview(workspaceId, count) {
  const suffix = count ? `&count=${encodeURIComponent(count)}` : "";
  return downloadExport(
    `/api/export/audio-overview?workspace_id=${encodeURIComponent(workspaceId)}${suffix}`,
    "studymind-audio-overview.wav",
    TIMEOUT_MS.audioExport);
}

export function getDocuments(workspaceId) {
  return apiFetch(
    `/api/documents?workspace_id=${encodeURIComponent(workspaceId)}`,
    {
      fallback: "Could not load your documents",
      // The list is polled while a document processes and must
      // reflect a just-finished upload at once; never serve it
      // from the HTTP cache.
      cache: "no-store",
    });
}

// Deletes one document; the backend removes its chunks and
// everything generated from it (204 on success).
export function deleteDocument(documentId) {
  return apiFetch(`/api/documents/${encodeURIComponent(documentId)}`, {
    method: "DELETE",
    responseType: "none",
    fallback: "Delete failed",
  });
}

// Re-embed a document whose embeddings failed (keyword fallback)
// or that failed processing, without delete/re-upload. Returns
// the document in "processing" state; the list polling then
// watches it settle ready/failed like a large upload.
export function retryDocumentEmbeddings(documentId) {
  return apiFetch(
    `/api/documents/${encodeURIComponent(documentId)}/retry-embeddings`,
    { method: "POST", fallback: "Embedding retry failed" });
}

export function addLinkSource(workspaceId, url) {
  return apiFetch("/api/documents/from-link", {
    method: "POST",
    json: { workspace_id: workspaceId, url },
    // Fetching and ingesting a remote page/video is upload-like work.
    timeoutMs: TIMEOUT_MS.upload,
    fallback: "Could not add that link",
  });
}
