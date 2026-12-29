import { getAccessToken } from "./auth";

const API = import.meta.env.VITE_API_URL || "";

// When the user is signed in, every API call carries their
// Supabase access token; the backend verifies it and scopes
// workspaces by owner. Signed out, no workspace data is visible.
async function authHeaders(extra = {}) {
  const token = await getAccessToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

export async function getWorkspaces() {
  const r = await fetch(`${API}/api/workspaces`,
                        { headers: await authHeaders() });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || "backend unreachable");
  }
  return r.json();
}

// Create a subject owned by the signed-in user. The backend
// refuses anonymous creation (401); that error is surfaced to
// the caller, never treated as success.
export async function createWorkspace(name, description = "") {
  const r = await fetch(`${API}/api/workspaces`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name, description }),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || "subject creation failed");
  }
  return r.json();
}

// Partial workspace update (rename, description, exam date). The
// patch carries only the fields to change; exam_date: null clears
// the date. Returns the updated workspace.
export async function updateWorkspace(workspaceId, patch) {
  const r = await fetch(`${API}/api/workspaces/${workspaceId}`, {
    method: "PATCH",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || "workspace update failed");
  }
  return r.json();
}

export async function askQuestion(question, workspaceId, style = "standard", hyde = false) {
  const r = await fetch(`${API}/api/chat/ask`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ question, workspace_id: workspaceId, style, hyde }),
  });
  return r.json();
}

export async function getDueFlashcards(workspaceId) {
  const r = await fetch(`${API}/api/generate/flashcards/due?workspace_id=${workspaceId}`,
                        { headers: await authHeaders() });
  return r.json();
}

export async function reviewFlashcard(flashcardId, grade) {
  const r = await fetch(`${API}/api/generate/flashcards/review`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ flashcard_id: flashcardId, grade }),
  });
  return r.json();
}

export async function uploadPdf(workspaceId, file) {
  const form = new FormData();
  form.append("file", file);
  const r = await fetch(`${API}/api/documents/upload?workspace_id=${workspaceId}`, {
    method: "POST", body: form, headers: await authHeaders(),
  });
  return r.json();
}

// count is the user's explicit choice from the UI selector;
// it is always sent, never assumed here.
export async function generate(kind, workspaceId, count) {
  const r = await fetch(`${API}/api/generate/${kind}`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ workspace_id: workspaceId, count }),
  });
  return r.json();
}

export async function getAnalytics(workspaceId) {
  const r = await fetch(`${API}/api/analytics/overview?workspace_id=${workspaceId}`,
                        { headers: await authHeaders() });
  if (!r.ok) throw new Error("analytics unavailable");
  return r.json();
}

// File downloads go through fetch (not a bare <a href>) so the
// Authorization header above still applies when accounts are on;
// the blob is then handed to a temporary anchor to save the file.
export async function downloadExport(path, fallbackName) {
  const r = await fetch(`${API}${path}`, { headers: await authHeaders() });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || "export failed");
  }
  const disposition = r.headers.get("Content-Disposition") || "";
  const name = disposition.match(/filename="([^"]+)"/)?.[1] || fallbackName;
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

export function exportFlashcards(workspaceId) {
  return downloadExport(
    `/api/export/flashcards?workspace_id=${workspaceId}`,
    "studymind-flashcards.txt");
}

export function exportStudyPack(workspaceId) {
  return downloadExport(
    `/api/export/study-pack?workspace_id=${workspaceId}`,
    "studymind-study-pack.md");
}

export function exportAudioOverview(workspaceId, count) {
  const suffix = count ? `&count=${count}` : "";
  return downloadExport(
    `/api/export/audio-overview?workspace_id=${workspaceId}${suffix}`,
    "studymind-audio-overview.wav");
}

export async function getDocuments(workspaceId) {
  const r = await fetch(`${API}/api/documents?workspace_id=${workspaceId}`,
                        { headers: await authHeaders() });
  if (!r.ok) throw new Error("documents unavailable");
  return r.json();
}

// Deletes one document; the backend removes its chunks and
// everything generated from it (204 on success).
export async function deleteDocument(documentId) {
  const r = await fetch(`${API}/api/documents/${documentId}`, {
    method: "DELETE",
    headers: await authHeaders(),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || "delete failed");
  }
}

export async function addLinkSource(workspaceId, url) {
  const r = await fetch(`${API}/api/documents/from-link`, {
    method: "POST",
    headers: await authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ workspace_id: workspaceId, url }),
  });
  return r.json();
}
