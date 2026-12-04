import { useEffect, useState } from "react";
import {
  AUTH_CONFIGURED, getSession, onSessionChange,
  signIn, signOut, signUp,
} from "../auth";

// Compact account control for the sidebar. Renders nothing when the
// build has no Supabase config (VITE_SUPABASE_URL /
// VITE_SUPABASE_ANON_KEY) — accounts are opt-in per deployment, and
// without them the app is the anonymous app it always was.
export default function AccountControl() {
  const [session, setSession] = useState(getSession());
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => onSessionChange(setSession), []);

  if (!AUTH_CONFIGURED) return null;

  if (session) {
    return (
      <div className="account">
        <h2>Account</h2>
        <p className="hint">Signed in as {session.user?.email || "you"}.
          Your subjects are saved to your account and sync across
          your devices.</p>
        <button onClick={() => signOut()}>Sign out</button>
      </div>
    );
  }

  async function act(fn) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const data = await fn(email, password);
      if (fn === signUp && data && !data.access_token) {
        setNotice("Account created — check your email to confirm, " +
                  "then sign in.");
      }
    } catch (e) {
      setError(e.message || "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="account">
      <h2>Account</h2>
      <input type="email" placeholder="Email" value={email}
             onChange={(e) => setEmail(e.target.value)} />
      <input type="password" placeholder="Password" value={password}
             onChange={(e) => setPassword(e.target.value)} />
      {error && <p className="account-error">{error}</p>}
      {notice && <p className="hint">{notice}</p>}
      <div className="account-row">
        <button disabled={busy || !email || !password}
                onClick={() => act(signIn)}>Sign in</button>
        <button disabled={busy || !email || !password}
                onClick={() => act(signUp)}>Sign up</button>
      </div>
      <p className="hint">Optional — StudyMind works without an
        account; signing in makes your subjects yours and syncs them
        across devices.</p>
    </div>
  );
}
