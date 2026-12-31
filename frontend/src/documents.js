// Pure document-list logic for async ingestion, kept out of the
// component so it can be unit-tested with plain node --test.
//
// Backend contract: a document dict carries status
// ("processing" | "ready" | "failed"), error, and warning.
// Documents ingested before async upload existed may have no
// status at all; those are ready. A large upload returns at once
// with status "processing" and becomes ready (searchable) or
// failed in the background; the documents list reflects the
// transition, so the UI polls it while anything is processing.

export const POLL_INTERVAL_MS = 3_000;
// Poll at most 10 minutes: the backend stale sweep marks a
// document still processing after 20 minutes as failed, so
// polling past ~10 minutes only waits on a job that either
// finishes and shows on the next manual refresh or is healed to
// failed by that sweep — never poll forever.
export const POLL_MAX_MS = 10 * 60_000;

export function docStatus(doc) {
  if (doc?.status === "processing" || doc?.status === "failed") {
    return doc.status;
  }
  return "ready";
}

export function hasProcessingDocuments(docs) {
  return Array.isArray(docs) && docs.some((d) => docStatus(d) === "processing");
}

function sameId(a, b) {
  return a != null && b != null && String(a) === String(b);
}

// Optimistically merge a just-ingested document into the list the
// user is already looking at, so it appears immediately even if
// the follow-up GET is slow, fails, or returns a stale list.
// Server order is created_at ascending, so a new document appends;
// a document already present (same id) is replaced in place.
export function mergeDocument(docs, doc) {
  const current = Array.isArray(docs) ? docs : [];
  if (!doc) return current;
  const index = current.findIndex((d) => sameId(d?.id, doc.id));
  if (index === -1) return [...current, doc];
  const next = [...current];
  next[index] = doc;
  return next;
}

// Reconcile a fresh server list with what is on screen. The
// server order wins, except that locally confirmed documents in
// preserveIds (just returned by an upload/link ingest) that the
// server list does not show yet are kept, appended in their
// current order — a stale GET must not make a confirmed upload
// vanish from the list until reload.
export function reconcileDocuments(serverDocs, currentDocs, preserveIds) {
  const server = Array.isArray(serverDocs) ? serverDocs : [];
  const current = Array.isArray(currentDocs) ? currentDocs : [];
  const preserve = preserveIds instanceof Set ? preserveIds : new Set(preserveIds || []);
  if (!preserve.size) return server;
  const missing = current.filter(
    (d) => d?.id != null && preserve.has(String(d.id))
      && !server.some((s) => sameId(s?.id, d.id)));
  return missing.length ? [...server, ...missing] : server;
}

// Documents that were processing in prevDocs and have settled
// (ready or failed) in nextDocs, in nextDocs order. A document
// that disappears from the list (deleted) is not a transition.
export function findStatusTransitions(prevDocs, nextDocs) {
  const prev = Array.isArray(prevDocs) ? prevDocs : [];
  const next = Array.isArray(nextDocs) ? nextDocs : [];
  const transitions = [];
  for (const doc of next) {
    const before = prev.find((d) => sameId(d?.id, doc?.id));
    if (before && docStatus(before) === "processing" && docStatus(doc) !== "processing") {
      transitions.push({ doc, from: "processing", to: docStatus(doc) });
    }
  }
  return transitions;
}

function countLabel(n, noun) {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

function sizeLabel(doc) {
  const parts = [];
  if (doc?.pages != null) parts.push(countLabel(doc.pages, "page"));
  if (doc?.chunk_count != null) parts.push(countLabel(doc.chunk_count, "chunk"));
  return parts.join(", ");
}

export function processingMessage(doc) {
  return `Processing ${doc.filename} — embedding your notes in the background. `
    + "It will become searchable when ready; you can keep using StudyMind.";
}

export function readyMessage(doc) {
  const size = sizeLabel(doc);
  return `Ready: ${doc.filename}${size ? ` — ${size}` : ""}`
    + `${doc.warning ? ` — ${doc.warning}` : ""}`;
}

export function failedMessage(doc) {
  const reason = doc.error || "processing did not finish";
  return `Failed: ${doc.filename} — ${reason}. `
    + "Delete it below and re-upload the file to try again.";
}

// One-line status under the filename in the material list.
export function docStatusLine(doc) {
  const status = docStatus(doc);
  const size = sizeLabel(doc).replace(", ", " · ");
  if (status === "processing") {
    return `Processing…${size ? ` · ${size}` : ""}`;
  }
  if (status === "failed") {
    const reason = doc.error || "processing did not finish";
    return `Failed — ${reason} · Delete it and re-upload to try again`;
  }
  // Explicit Ready label: chunk counts alone never said whether
  // the document is actually searchable yet.
  let line = size ? `Ready · ${size}` : "Ready";
  if (doc.pages_needing_ocr) {
    const ocr = `${countLabel(doc.pages_needing_ocr, "page")} awaiting OCR`;
    line = line ? `${line} · ${ocr}` : ocr;
  }
  if (doc.warning) line = line ? `${line} · ${doc.warning}` : doc.warning;
  return line;
}

// A settled document can retry embeddings when it failed, or when
// it is ready only via keyword fallback (warning says so).
export function canRetryEmbeddings(doc) {
  const status = docStatus(doc);
  if (status === "failed") return true;
  return status === "ready"
    && /keyword fallback/i.test(doc?.warning || "");
}
