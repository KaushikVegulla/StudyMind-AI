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

// import.meta.env exists under Vite; the guard keeps this module
// importable from plain node --test, where it is undefined.
const ENV = import.meta.env || {};
const SUPABASE_URL = ENV.VITE_SUPABASE_URL || "";
const SUPABASE_ANON_KEY = ENV.VITE_SUPABASE_ANON_KEY || "";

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

function toSession(data, fallbackUser = null) {
  return {
    access_token: data.access_token,
    refresh_token: data.refresh_token,
    expires_at: Math.floor(Date.now() / 1000) + (data.expires_in || 3600),
    // A refresh response is not guaranteed to repeat the user;
    // keep the known one rather than dropping the identity (which
    // would look like a sign-out to session listeners).
    user: data.user ? { id: data.user.id, email: data.user.email } : fallbackUser,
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
    // Carry the status (and Supabase error code when present) so
    // the refresh path can tell an explicit invalid-grant refusal
    // apart from a transient failure. Network failures never reach
    // here: fetch itself rejects, with no status attached.
    const err = new Error(
      data.error_description || data.msg || data.error ||
      `Sign-in failed (${r.status})`);
    err.status = r.status;
    err.code = data.error_code || data.error || null;
    throw err;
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

// Single-flight refresh: parallel getAccessToken() calls (the app
// fires several API calls at once on load) share one refresh
// request instead of racing the same refresh token — Supabase
// rotates refresh tokens, so a second parallel refresh can be
// refused as reuse and would previously have signed the user out.
let refreshPromise = null;
let refreshFor = null;

async function refreshSession(startingSession) {
  try {
    const data = await authRequest("token?grant_type=refresh_token", {
      refresh_token: startingSession.refresh_token,
    });
    // The user may have signed out (or in as someone else) while
    // the refresh was in flight; never resurrect or overwrite
    // that newer session state.
    if (session !== startingSession) return session?.access_token ?? null;
    saveSession(toSession(data, startingSession.user));
    return session.access_token;
  } catch (err) {
    if (session !== startingSession) return session?.access_token ?? null;
    if (err && (err.status === 400 || err.status === 401)) {
      // The token endpoint explicitly refused the refresh token
      // (invalid grant): the session is genuinely over.
      saveSession(null);
      return null;
    }
    // Transient failure — offline, DNS, 429, 5xx, a proxy error
    // page: keep the stored session so the next call can retry
    // the refresh, and hand back the current access token (it may
    // still be accepted; if not, the API error is surfaced).
    // Signing the user out over a network blip is never right.
    return startingSession.access_token;
  }
}

export async function getAccessToken() {
  if (!AUTH_CONFIGURED || !session) return null;
  const now = Math.floor(Date.now() / 1000);
  if (session.expires_at - REFRESH_SKEW_SECONDS > now) {
    return session.access_token;
  }
  if (!session.refresh_token) {
    // Nothing to refresh with: the stored session is unusable.
    saveSession(null);
    return null;
  }
  if (refreshPromise && refreshFor === session) return refreshPromise;
  const starting = session;
  const prior = refreshPromise;
  const promise = (async () => {
    // A refresh for a previous session is still in flight (the
    // user switched accounts mid-refresh): let it settle first so
    // refreshes never overlap, then refresh the current session.
    if (prior) await prior.catch(() => null);
    if (session !== starting) return session?.access_token ?? null;
    return refreshSession(starting);
  })();
  refreshFor = starting;
  refreshPromise = promise;
  promise.finally(() => {
    if (refreshPromise === promise) {
      refreshPromise = null;
      refreshFor = null;
    }
  }).catch(() => {});
  return promise;
}
