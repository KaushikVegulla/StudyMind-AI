import assert from "node:assert/strict";
import test from "node:test";
import {
  canRetryEmbeddings,
  docStatus,
  docStatusLine,
  failedMessage,
  findStatusTransitions,
  hasProcessingDocuments,
  mergeDocument,
  processingMessage,
  readyMessage,
  reconcileDocuments,
} from "./documents.js";

const ready = { id: "1", filename: "notes.txt", pages: 2, chunk_count: 3, status: "ready" };
const processing = { id: "2", filename: "big.pdf", pages: 40, chunk_count: 120, status: "processing" };
const failed = { id: "3", filename: "scan.pdf", pages: 5, chunk_count: 0, status: "failed", error: "OCR timed out" };

test("status defaults to ready for old docs without one", () => {
  assert.equal(docStatus({ id: "9", filename: "old.txt" }), "ready");
  assert.equal(docStatus({ status: "something-else" }), "ready");
  assert.equal(docStatus(processing), "processing");
  assert.equal(docStatus(failed), "failed");
  assert.equal(docStatus(null), "ready");
});

test("hasProcessingDocuments", () => {
  assert.equal(hasProcessingDocuments([ready, processing]), true);
  assert.equal(hasProcessingDocuments([ready, failed]), false);
  assert.equal(hasProcessingDocuments([]), false);
  assert.equal(hasProcessingDocuments(null), false);
});

test("mergeDocument appends a new doc (created_at asc) without mutating", () => {
  const docs = [ready];
  const next = mergeDocument(docs, processing);
  assert.deepEqual(next.map((d) => d.id), ["1", "2"]);
  assert.deepEqual(docs.map((d) => d.id), ["1"]);
});

test("mergeDocument replaces by id in place, id type-insensitive", () => {
  const settled = { ...processing, status: "ready" };
  const next = mergeDocument([ready, processing], settled);
  assert.deepEqual(next.map((d) => d.id), ["1", "2"]);
  assert.equal(next[1].status, "ready");
  assert.equal(mergeDocument([{ id: 7, filename: "a.txt" }], { id: "7", filename: "a.txt", status: "ready" }).length, 1);
});

test("mergeDocument handles a not-yet-loaded list", () => {
  assert.deepEqual(mergeDocument(null, ready), [ready]);
  assert.deepEqual(mergeDocument(null, null), []);
  assert.deepEqual(mergeDocument([ready], null), [ready]);
});

test("reconcileDocuments keeps a confirmed upload missing from a stale GET", () => {
  const stale = [ready];
  const current = [ready, processing];
  const next = reconcileDocuments(stale, current, new Set(["2"]));
  assert.deepEqual(next.map((d) => d.id), ["1", "2"]);
});

test("reconcileDocuments lets the server list win otherwise", () => {
  // Server now includes the upload: no duplicate, server copy used.
  const settled = { ...processing, status: "ready" };
  const next = reconcileDocuments([ready, settled], [ready, processing], new Set(["2"]));
  assert.deepEqual(next, [ready, settled]);
  // Nothing preserved: a doc deleted elsewhere disappears.
  assert.deepEqual(reconcileDocuments([ready], [ready, processing], new Set()), [ready]);
  assert.deepEqual(reconcileDocuments(null, [ready], null), []);
});

test("findStatusTransitions reports processing -> ready/failed only", () => {
  const settledReady = { ...processing, status: "ready" };
  const transitions = findStatusTransitions(
    [ready, processing, failed],
    [ready, settledReady, failed]);
  assert.deepEqual(transitions.map((t) => [t.doc.id, t.from, t.to]),
    [["2", "processing", "ready"]]);

  const settledFailed = { ...processing, status: "failed", error: "boom" };
  assert.deepEqual(
    findStatusTransitions([processing], [settledFailed]).map((t) => t.to),
    ["failed"]);
  // Still processing, newly appeared, or deleted: no transition.
  assert.deepEqual(findStatusTransitions([processing], [processing]), []);
  assert.deepEqual(findStatusTransitions([], [ready]), []);
  assert.deepEqual(findStatusTransitions([processing], []), []);
  assert.deepEqual(findStatusTransitions(null, null), []);
});

test("messages name the file and what happens next", () => {
  assert.match(processingMessage(processing), /^Processing big\.pdf — /);
  assert.match(processingMessage(processing), /searchable when ready/);
  assert.equal(readyMessage({ ...processing, status: "ready" }),
    "Ready: big.pdf — 40 pages, 120 chunks");
  assert.equal(readyMessage({ filename: "one.txt", pages: 1, chunk_count: 1, warning: "2 pages were blank" }),
    "Ready: one.txt — 1 page, 1 chunk — 2 pages were blank");
  assert.match(failedMessage(failed), /^Failed: scan\.pdf — OCR timed out\./);
  assert.match(failedMessage(failed), /[Dd]elete it .* re-upload/);
  assert.match(failedMessage({ filename: "x.pdf" }), /processing did not finish/);
});

test("docStatusLine renders each status for the material list", () => {
  assert.equal(docStatusLine(processing), "Processing… · 40 pages · 120 chunks");
  assert.equal(docStatusLine(failed),
    "Failed — OCR timed out · Delete it and re-upload to try again");
  assert.equal(docStatusLine(ready), "Ready · 2 pages · 3 chunks");
  assert.equal(docStatusLine({ filename: "old.txt", pages: 1, chunk_count: 1 }),
    "Ready · 1 page · 1 chunk");
  assert.equal(docStatusLine({ filename: "new.txt" }), "Ready");
  assert.equal(docStatusLine({ ...ready, pages_needing_ocr: 1, warning: "low contrast" }),
    "Ready · 2 pages · 3 chunks · 1 page awaiting OCR · low contrast");
});

test("canRetryEmbeddings only for failed or keyword-fallback docs", () => {
  assert.equal(canRetryEmbeddings(failed), true);
  assert.equal(canRetryEmbeddings(
    { ...ready, warning: "search will use keyword fallback" }), true);
  assert.equal(canRetryEmbeddings(ready), false);
  assert.equal(canRetryEmbeddings(processing), false);
  assert.equal(canRetryEmbeddings(null), false);
});
