import assert from "node:assert/strict";
import test from "node:test";
import {
  ApiError,
  fetchWithTimeout,
  normalizeErrorDetail,
  parseErrorBody,
  readableErrorMessage,
  timeoutMessage,
} from "./apiErrors.js";

test("422 detail array becomes field: message pairs", () => {
  const detail = [
    { loc: ["body", "workspace_id"], msg: "Field required", type: "missing" },
    { loc: ["body", "count"], msg: "Input should be a valid integer", type: "int_parsing" },
  ];
  assert.equal(
    normalizeErrorDetail(detail),
    "workspace_id: Field required; count: Input should be a valid integer",
  );
  assert.equal(
    parseErrorBody(JSON.stringify({ detail }), { status: 422, fallback: "Generation failed" }),
    "workspace_id: Field required; count: Input should be a valid integer",
  );
});

test("detail string passes through", () => {
  assert.equal(normalizeErrorDetail("Workspace not found"), "Workspace not found");
  assert.equal(
    parseErrorBody(JSON.stringify({ detail: "Workspace not found" }),
      { status: 404, fallback: "Request failed" }),
    "Workspace not found",
  );
});

test("detail object forms are normalized, never [object Object]", () => {
  assert.equal(
    normalizeErrorDetail({ loc: ["query", "workspace_id"], msg: "Field required" }),
    "workspace_id: Field required",
  );
  assert.equal(normalizeErrorDetail({ message: "Quota exceeded" }), "Quota exceeded");
  assert.equal(
    normalizeErrorDetail({ error: { message: "Nested failure" } }),
    "Nested failure",
  );
  assert.equal(normalizeErrorDetail({ unexpected: true }), "");
  assert.equal(normalizeErrorDetail(null), "");
  assert.equal(normalizeErrorDetail(undefined), "");
});

test("non-JSON 502 HTML body becomes fallback plus status, no markup", () => {
  const html = "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head>" +
    "<body><h1>Bad Gateway</h1></body></html>";
  const msg = parseErrorBody(html, { status: 502, fallback: "Upload failed" });
  assert.equal(msg, "Upload failed (server responded 502)");
  assert.doesNotMatch(msg, /</);
});

test("plain-text and empty error bodies", () => {
  assert.equal(
    parseErrorBody("Service unavailable, retry shortly",
      { status: 503, fallback: "Request failed" }),
    "Service unavailable, retry shortly",
  );
  assert.equal(
    parseErrorBody("", { status: 500, fallback: "Request failed" }),
    "Request failed (server responded 500)",
  );
  assert.equal(
    parseErrorBody(JSON.stringify({ message: "Slow down" }),
      { status: 429, fallback: "Request failed" }),
    "Slow down",
  );
  assert.equal(
    parseErrorBody(JSON.stringify({ detail: { code: 7 } }),
      { status: 400, fallback: "Request failed" }),
    "Request failed (server responded 400)",
  );
});

test("readableErrorMessage handles Errors, payloads and junk", () => {
  assert.equal(readableErrorMessage(new ApiError("Nope", 404), "Fallback"), "Nope");
  assert.equal(readableErrorMessage(new Error("Boom"), "Fallback"), "Boom");
  assert.equal(
    readableErrorMessage({ detail: [{ loc: ["body", "url"], msg: "Invalid URL" }] }, "Fallback"),
    "url: Invalid URL",
  );
  assert.equal(readableErrorMessage({}, "Fallback"), "Fallback");
  assert.equal(readableErrorMessage(null, "Fallback"), "Fallback");
  assert.equal(readableErrorMessage(new Error("[object Object]"), "Fallback"), "Fallback");
});

test("timeout aborts the fetch and throws a readable ApiError", async () => {
  const hangingFetch = (url, init) => new Promise((resolve, reject) => {
    init.signal.addEventListener("abort", () => {
      const err = new Error("The operation was aborted");
      err.name = "AbortError";
      reject(err);
    });
  });
  await assert.rejects(
    fetchWithTimeout(hangingFetch, "/api/chat/ask", {}, 20),
    (err) => {
      assert.ok(err instanceof ApiError);
      assert.equal(err.status, 0);
      assert.match(err.message, /timed out/);
      return true;
    },
  );
  assert.match(timeoutMessage(90_000), /90 seconds/);
  assert.match(timeoutMessage(1_000), /1 second\b/);
});

test("fetchWithTimeout passes responses and network errors through", async () => {
  const okFetch = async (url, init) => {
    assert.ok(init.signal instanceof AbortSignal);
    return { ok: true, status: 200 };
  };
  const r = await fetchWithTimeout(okFetch, "/api/workspaces", {}, 5_000);
  assert.equal(r.status, 200);

  const networkError = new TypeError("fetch failed");
  await assert.rejects(
    fetchWithTimeout(async () => { throw networkError; }, "/x", {}, 5_000),
    (err) => err === networkError,
  );
});

test("api.js imports cleanly under node and re-exports the helpers", async () => {
  const api = await import("./api.js");
  assert.equal(typeof api.getWorkspaces, "function");
  assert.equal(typeof api.uploadPdf, "function");
  assert.equal(api.normalizeErrorDetail("x"), "x");
  assert.equal(api.parseErrorBody("", { status: 502, fallback: "F" }),
    "F (server responded 502)");
});
