// Optional Supabase accounts (Batch 4, Gap 5).
//
// Accounts exist only when the operator builds the frontend with
// VITE_SUPABASE_URL + VITE_SUPABASE_ANON_KEY set. Without them this
// module is inert: AUTH_CONFIGURED is false, the account control
// renders nothing, and api.js sends no Authorization header — the
// app behaves exactly as it did before accounts.
//
// Sign-in talks to Supabase Auth's REST endpoints directly with
// fetch (no @supabase/supabase-js dependency, matching this
// codebase's dependency-light frontend). The session is kept in
// localStorage; api.js asks getAccessToken() for the current token
// per request, and an expired access token is refreshed with the
// stored refresh token. The anon key is a public client key by
// design — the backend verifies the JWT itself, so nothing here is
// trusted on its own.

const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL || "";
const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY || "";

export const AUTH_CONFIGURED = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

const STORAGE_KEY = "studymind.session";
const REFRESH_SKEW_SECONDS = 30;

let session = loadSession();
const listeners = new Set();

function loadSession() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function saveSession(next) {
  session = next;
  try {
    if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage unavailable (private mode): the session just lasts
    // for this page load, held in the module variable.
  }
  listeners.forEach((fn) => fn(session));
}

export function getSession() {
  return session;
}

export function onSessionChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function toSession(data) {
  return {
    access_token: data.access_token,
    refresh_token: data.refresh_token,
    expires_at: Math.floor(Date.now() / 1000) + (data.expires_in || 3600),
    user: data.user ? { id: data.user.id, email: data.user.email } : null,
  };
}

async function authRequest(path, body, accessToken) {
  const headers = {
    apikey: SUPABASE_ANON_KEY,
    "Content-Type": "application/json",
  };
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  const r = await fetch(`${SUPABASE_URL}/auth/v1/${path}`, {
    method: "POST",
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    throw new Error(
      data.error_description || data.msg || data.error ||
      `Sign-in failed (${r.status})`);
  }
  return data;
}

export async function signUp(email, password) {
  const data = await authRequest("signup", { email, password });
  // With email confirmation disabled Supabase returns a session
  // immediately; with it enabled only a user comes back and the
  // caller stays signed out until they confirm and sign in.
  if (data.access_token) saveSession(toSession(data));
  return data;
}

export async function signIn(email, password) {
  const data = await authRequest("token?grant_type=password",
                                 { email, password });
  saveSession(toSession(data));
  return data;
}

export async function signOut() {
  const token = session && session.access_token;
  if (token) {
    // Best effort: even if the network call fails, the local
    // session is dropped below.
    await authRequest("logout", null, token).catch(() => {});
  }
  saveSession(null);
}

export async function getAccessToken() {
  if (!AUTH_CONFIGURED || !session) return null;
  const now = Math.floor(Date.now() / 1000);
  if (session.expires_at - REFRESH_SKEW_SECONDS > now) {
    return session.access_token;
  }
  try {
    const data = await authRequest("token?grant_type=refresh_token", {
      refresh_token: session.refresh_token,
    });
    saveSession(toSession(data));
    return session.access_token;
  } catch {
    saveSession(null);
    return null;
  }
}
