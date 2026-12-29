// Pure helpers for turning whatever the backend (or a proxy in
// front of it) sent back into a message a person can read.
//
// This module deliberately touches no DOM, storage or Vite env, so
// node --test can import it directly (see apiErrors.test.mjs).
// api.js is the only caller in the app; it re-exports these so
// components never have to render a raw `detail` value themselves.

// An Error that also carries the HTTP status (0 when no response
// arrived at all: network failure or timeout).
export class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

// FastAPI validation errors carry loc like ["body", "workspace_id"]
// or ["query", "count"]. The leading segment names where the value
// came from, not the field, so it is dropped; the rest is the field
// path the user can act on.
function fieldName(loc) {
  if (!Array.isArray(loc)) return "";
  const parts = loc
    .map((p) => String(p))
    .filter((p) => p && !["body", "query", "path", "header", "cookie"].includes(p));
  return parts.join(".");
}

// Normalize a FastAPI `detail` value — string, 422 array of
// {loc, msg, type}, or a single object — to one readable string.
// Returns "" when nothing readable is in there, so callers can
// substitute their own fallback instead of showing "[object Object]".
export function normalizeErrorDetail(detail) {
  if (detail == null) return "";
  if (typeof detail === "string") return detail.trim();
  if (typeof detail === "number" || typeof detail === "boolean") {
    return String(detail);
  }
  if (Array.isArray(detail)) {
    return detail
      .map((item) => normalizeErrorDetail(item))
      .filter(Boolean)
      .join("; ");
  }
  if (typeof detail === "object") {
    const msg =
      normalizeErrorDetail(detail.msg) ||
      normalizeErrorDetail(detail.message) ||
      normalizeErrorDetail(detail.detail) ||
      normalizeErrorDetail(detail.error_description) ||
      normalizeErrorDetail(detail.error);
    if (!msg) return "";
    const field = fieldName(detail.loc);
    return field ? `${field}: ${msg}` : msg;
  }
  return "";
}

// Turn an error response body (already read as text) into a
// readable message. JSON bodies contribute their detail/message;
// a short plain-text body is shown as-is; an HTML error page from
// a proxy (the classic 502 while the backend wakes up) is never
// dumped into the UI — the fallback plus status stands in for it.
export function parseErrorBody(bodyText, { status = 0, fallback = "Request failed" } = {}) {
  const text = typeof bodyText === "string" ? bodyText.trim() : "";
  if (text) {
    try {
      const parsed = JSON.parse(text);
      if (typeof parsed === "string" && parsed.trim()) return parsed.trim();
      if (Array.isArray(parsed)) {
        const msg = normalizeErrorDetail(parsed);
        if (msg) return msg;
      }
      if (parsed && typeof parsed === "object") {
        const msg =
          normalizeErrorDetail(parsed.detail) ||
          normalizeErrorDetail(parsed.message) ||
          normalizeErrorDetail(parsed.error_description) ||
          normalizeErrorDetail(parsed.error);
        if (msg) return msg;
      }
    } catch {
      // Not JSON: fall through to the plain-text / HTML handling.
      const looksLikeHtml = /^</.test(text) || /<html[\s>]/i.test(text);
      if (!looksLikeHtml && text.length <= 300) return text;
    }
  }
  return status ? `${fallback} (server responded ${status})` : fallback;
}

// Readable message for anything a catch block might receive:
// our ApiError, a plain Error, a string, or a raw backend payload
// object. Never returns "[object Object]".
export function readableErrorMessage(err, fallback = "Something went wrong") {
  if (typeof err === "string" && err.trim()) return err.trim();
  if (err && typeof err === "object") {
    const fromDetail =
      normalizeErrorDetail(err.detail) ||
      normalizeErrorDetail(err.message && err.message !== "[object Object]"
        ? err.message
        : "");
    if (fromDetail) return fromDetail;
  }
  return fallback;
}

export function timeoutMessage(timeoutMs) {
  const seconds = Math.round(timeoutMs / 1000);
  return `The request timed out after ${seconds} second${seconds === 1 ? "" : "s"} — ` +
    "the server may still be working. Please try again.";
}

// fetch with an AbortController deadline. A deadline expiry becomes
// an ApiError with a readable timeout message; every other outcome
// (response, network rejection) passes through untouched for the
// caller to classify. fetchImpl is injectable for tests.
export async function fetchWithTimeout(fetchImpl, url, init = {}, timeoutMs) {
  if (!timeoutMs || timeoutMs <= 0) return fetchImpl(url, init);
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    return await fetchImpl(url, { ...init, signal: controller.signal });
  } catch (err) {
    if (timedOut) throw new ApiError(timeoutMessage(timeoutMs), 0);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}
