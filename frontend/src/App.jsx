import { Component, useCallback, useEffect, useRef, useState } from "react";
import ChatPanel from "./components/ChatPanel";
import GeneratePanel from "./components/GeneratePanel";
import ProgressPanel from "./components/ProgressPanel";
import AccountControl from "./components/AccountControl";
import TutorialProvider, { TutorialReplayButton } from "./tutorial/TutorialProvider";
import { createWorkspace, deleteWorkspace, getAnalytics, getWorkspaces, readableErrorMessage, updateWorkspace } from "./api";
import { AUTH_CONFIGURED, getSession, onSessionChange } from "./auth";
import { coldStartAttemptTimeoutMs, coldStartDelayMs, shouldAutoRetry } from "./coldStart";

// Subjects come only from the API, scoped to the signed-in user.
// There are no built-in subjects: before the API returns (and for
// anonymous visitors) the subject list is empty.

const TABS = [
  {
    id: "ask",
    label: "Ask",
    icon: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <path d="M21 12a8 8 0 0 1-8 8H5l-2 2V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z" />
      </svg>
    ),
  },
  {
    id: "material",
    label: "Material",
    icon: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V4H6.5A2.5 2.5 0 0 0 4 6.5v13z" />
        <path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5" />
      </svg>
    ),
  },
  {
    id: "progress",
    label: "Progress",
    icon: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <path d="M3 3v18h18" />
        <path d="M7 15l4-5 3 3 5-7" />
      </svg>
    ),
  },
];

function avatarInitials(email) {
  if (!email) return null;
  const letters = email.replace(/[^a-zA-Z]/g, "");
  return letters ? letters.slice(0, 2).toUpperCase() : null;
}

function CreateSubjectForm({ onCreated }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(e) {
    e.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const ws = await createWorkspace(name.trim(), description.trim());
      setName("");
      setDescription("");
      onCreated(ws);
    } catch (err) {
      setError(readableErrorMessage(err, "Could not create the subject"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="create-subject" data-tutorial="create-subject" onSubmit={submit}>
      <label>
        Subject name
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. the subject you are studying"
          maxLength={80}
          required
        />
      </label>
      <label>
        Description (optional)
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="What this subject covers"
        />
      </label>
      {error && <p className="account-error">{error}</p>}
      <button type="submit" disabled={busy || !name.trim()}>
        {busy ? "Creating…" : "Create subject"}
      </button>
    </form>
  );
}

// Rename / delete the active subject. Delete is destructive
// (material, cards and generated items go with it), so it needs
// an explicit confirm naming the subject.
function ManageSubjectForm({ workspace, onRenamed, onDeleted }) {
  const [name, setName] = useState(workspace.name);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function rename(e) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || trimmed === workspace.name || busy) return;
    setBusy("rename"); setError(""); setSaved(false);
    try {
      const ws = await updateWorkspace(workspace.id, { name: trimmed });
      setSaved(true);
      onRenamed(ws);
    } catch (err) {
      setError(readableErrorMessage(err, "Could not rename the subject"));
    } finally { setBusy(""); }
  }

  async function remove() {
    if (busy) return;
    if (!window.confirm(
      `Delete "${workspace.name}" and all its material, flashcards and generated items? This cannot be undone.`)) {
      return;
    }
    setBusy("delete"); setError("");
    try {
      await deleteWorkspace(workspace.id);
      onDeleted(workspace.id);
    } catch (err) {
      setError(readableErrorMessage(err, "Could not delete the subject"));
      setBusy("");
    }
  }

  return (
    <div className="manage-subject">
      <form onSubmit={rename} className="row">
        <label>
          Subject name
          <input
            value={name}
            maxLength={80}
            onChange={(e) => { setName(e.target.value); setSaved(false); }}
            aria-label={`Rename ${workspace.name}`}
          />
        </label>
        <button type="submit" disabled={busy || !name.trim() || name.trim() === workspace.name}>
          {busy === "rename" ? "Saving…" : "Rename"}
        </button>
      </form>
      {saved && <p className="mode" role="status">Saved.</p>}
      {error && <p className="account-error" role="alert">{error}</p>}
      <button type="button" className="danger-link" disabled={Boolean(busy)} onClick={remove}>
        {busy === "delete" ? "Deleting…" : `Delete ${workspace.name}`}
      </button>
    </div>
  );
}

// Last line of defence: a render error anywhere below shows a
// readable fallback with a way out, never a white screen.
class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error("StudyMind render error:", error, info);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="app">
        <div className="main-col">
          <div className="panes">
            <div className="pane-inner empty-state">
              <h2>Something went wrong</h2>
              <p className="hint">
                {readableErrorMessage(
                  this.state.error,
                  "The page hit an unexpected error.")}
              </p>
              <p className="hint">
                Your subjects and material are saved on the server —
                reloading the page should bring everything back.
              </p>
              <button
                type="button"
                onClick={() => window.location.reload()}
              >
                Reload
              </button>
            </div>
          </div>
        </div>
      </div>
    );
  }
}

export default function App() {
  return (
    <ErrorBoundary>
      <AppContent />
    </ErrorBoundary>
  );
}

function AppContent() {
  const [workspaces, setWorkspaces] = useState([]);
  const [active, setActive] = useState(null);
  // Bumped on sign in/out so the workspace list reloads scoped to
  // the new caller (only their own subjects).
  const [sessionTick, setSessionTick] = useState(0);
  // Bumped when study data changes (cards generated or reviewed,
  // documents added or removed) so the badge and Progress reload.
  const [dataTick, setDataTick] = useState(0);
  const [tab, setTab] = useState("ask");
  const [accountOpen, setAccountOpen] = useState(false);
  const [session, setSession] = useState(getSession());
  // Workspace-scoped analytics for the active subject: feeds the
  // app bar's exam mini-line and the Progress tab's due badge.
  const [overview, setOverview] = useState(null);
  // False until the workspace fetch for the current session
  // settles: until then no subject is shown at all.
  const [wsLoaded, setWsLoaded] = useState(false);
  const [wsError, setWsError] = useState("");
  // Cold-start auto-retry count for the current load; >0 means
  // the backend is (probably) still waking and the shell says so.
  const [wsRetry, setWsRetry] = useState(0);
  const [wsSlow, setWsSlow] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);

  // The user id the current UI state belongs to. Session events
  // for the same user (a token refresh) must not wipe the screen;
  // only an actual identity change — sign-in, sign-out, or
  // switching accounts — clears it.
  const prevUserIdRef = useRef(getSession()?.user?.id ?? null);
  const askScrollRef = useRef(null);
  const materialPaneRef = useRef(null);
  const progressPaneRef = useRef(null);

  useEffect(() => onSessionChange((s) => {
    setSession(s);
    const nextUserId = s?.user?.id ?? null;
    if (nextUserId === prevUserIdRef.current) {
      // Same user, new tokens (a refresh): keep workspaces, the
      // active subject, the overview and every pane exactly as
      // they are — refreshing a token is not a sign-out.
      return;
    }
    prevUserIdRef.current = nextUserId;
    // Identity changed: clear the previous caller's subjects
    // immediately, before the reload — sign-in, sign-out and user
    // switches must never show stale chips or keep a stale active
    // subject (the panes unmount while active is null, clearing
    // their state too).
    setWorkspaces([]);
    setActive(null);
    setOverview(null);
    setWsLoaded(false);
    setWsError("");
    setWsRetry(0);
    setAddOpen(false);
    setManageOpen(false);
    setSessionTick((t) => t + 1);
  }), []);

  useEffect(() => {
    // Signed-out visitors get the sign-in shell instantly: no
    // workspace fetch, so a slow cold start never leaves them
    // staring at a loading or error state for subjects they
    // cannot see anyway.
    if (!session) {
      setWorkspaces([]);
      setActive(null);
      setWsError("");
      setWsLoaded(true);
      return undefined;
    }
    let cancelled = false;
    let timer = null;
    setWsSlow(false);
    const slowTimer = setTimeout(() => { if (!cancelled) setWsSlow(true); }, 5_000);
    // Cold start: a transient failure (no response, or the
    // proxy reporting the backend still waking) retries on its
    // own with backoff — the shell stays up saying so, and no
    // manual Try again is needed. Only a final failure (auth,
    // validation, or the schedule exhausted) shows the error.
    const startedAt = Date.now();
    const attempt = (n) => {
      const timeoutMs = coldStartAttemptTimeoutMs(Date.now() - startedAt);
      if (timeoutMs === null) {
        setWsError("Could not load your subjects — the server took too long to wake.");
        setWsLoaded(true);
        return;
      }
      getWorkspaces({ timeoutMs })
        .then((ws) => {
          if (cancelled) return;
          const list = Array.isArray(ws) ? ws : [];
          setWorkspaces(list);
          setActive(list.length ? list[0].id : null);
          setWsError("");
          setWsRetry(0);
          setWsLoaded(true);
        })
        .catch((err) => {
          if (cancelled) return;
          if (shouldAutoRetry(err, n + 1, Date.now() - startedAt)) {
            setWsRetry(n + 1);
            timer = setTimeout(() => { if (!cancelled) attempt(n + 1); },
              coldStartDelayMs(n + 1));
            return;
          }
          setWorkspaces([]);
          setActive(null);
          setWsRetry(0);
          setWsError(readableErrorMessage(err, "Could not load your subjects"));
          setWsLoaded(true);
        });
    };
    attempt(0);
    return () => { cancelled = true; if (timer) clearTimeout(timer); clearTimeout(slowTimer); };
  }, [sessionTick]);

  useEffect(() => {
    if (!active) { setOverview(null); return undefined; }
    let cancelled = false;
    getAnalytics(active)
      .then((d) => { if (!cancelled) setOverview(d); })
      .catch(() => { if (!cancelled) setOverview(null); });
    return () => { cancelled = true; };
  }, [active, sessionTick, dataTick]);

  // A workspace PATCH (today only the exam date uses it) returns the
  // updated workspace: swap it into the list, and bump the tick so
  // the Progress panel reloads and shows the new countdown.
  const handleWorkspaceUpdated = (updated) => {
    setWorkspaces((list) => list.map((w) => (w.id === updated.id ? updated : w)));
    setDataTick((t) => t + 1);
  };

  const handleWorkspaceCreated = (ws) => {
    setWorkspaces((list) => [...list, ws]);
    setActive(ws.id);
    setWsLoaded(true);
    setWsError("");
    setAddOpen(false);
  };

  const handleWorkspaceDeleted = (deletedId) => {
    setManageOpen(false);
    // Compute outside any state updater: updaters must stay pure
    // (StrictMode may invoke them twice), so setActive is called
    // here, never as a side effect inside setWorkspaces.
    const next = workspaces.filter((w) => w.id !== deletedId);
    setWorkspaces(next);
    setActive(next.length ? next[0].id : null);
    setDataTick((t) => t + 1);
  };

  const bumpData = () => setDataTick((t) => t + 1);

  // All three panes stay mounted (hidden panes are display:none),
  // so per-tab state — a half-typed question, the chat thread,
  // generated output, scroll position — survives switching.
  // Re-tapping the active tab scrolls its pane back to the top
  // (Material Design 3 navigation behaviour).
  const selectTab = (name) => {
    if (name === tab) {
      const el = name === "ask" ? askScrollRef.current
        : name === "material" ? materialPaneRef.current
        : progressPaneRef.current;
      el?.scrollTo({ top: 0, behavior: "smooth" });
    } else {
      setTab(name);
    }
  };

  useEffect(() => {
    if (!accountOpen) return undefined;
    const onKey = (e) => { if (e.key === "Escape") setAccountOpen(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [accountOpen]);

  // Tutorial steps spotlight real surfaces: prepare the tab/form
  // a step points at before it is measured.
  const prepareTutorialStep = useCallback((stepId) => {
    if (stepId === "create-subject" && workspaces.length >= 1) setAddOpen(false);
    if (stepId === "add-notes") setTab("material");
    if (stepId === "ask") setTab("ask");
  }, [workspaces.length]);

  const activeWorkspace = workspaces.find((w) => w.id === active);
  // Only trust the overview when it describes the ACTIVE subject:
  // while the fetch for a newly picked subject is in flight, the
  // previous subject's exam date / due count must not render under
  // the new subject's name.
  const scoped = overview && overview.workspace_id === active
    ? overview : null;
  const dueCount = scoped?.flashcards?.due_now || 0;
  const exam = scoped?.exam || null;
  const initials = avatarInitials(session?.user?.email);

  return (
    <TutorialProvider
      signedIn={Boolean(session)}
      userId={session?.user?.id || null}
      workspaceCount={workspaces.length}
      wsLoaded={wsLoaded && !wsError}
      onPrepareStep={prepareTutorialStep}
    >
    <div className="app">
      <nav className="mainnav" role="tablist" aria-label="Main">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            className="navbtn"
            aria-selected={tab === t.id}
            onClick={() => selectTab(t.id)}
          >
            <span className="navicon">{t.icon}</span>
            <span className="navlabel">{t.label}</span>
            {t.id === "progress" && dueCount > 0 && (
              <span className="badge" aria-label={`${dueCount} items due now`}>
                {dueCount}
              </span>
            )}
          </button>
        ))}
      </nav>

      <div className="main-col">
        <header className="appbar">
          <div className="logo" data-tutorial="welcome">Study<span>Mind</span></div>
          <div className="exam-mini">
            {exam && exam.status !== "passed" ? (
              <>
                {activeWorkspace?.name} exam
                <b>{exam.days_left === 0
                  ? "Today"
                  : `${exam.days_left} day${exam.days_left === 1 ? "" : "s"} left`}</b>
              </>
            ) : exam ? (
              <>
                {activeWorkspace?.name} exam
                <b>Date passed</b>
              </>
            ) : (
              <b>{activeWorkspace?.name || ""}</b>
            )}
          </div>
          <div className="account-wrap">
            <button
              type="button"
              className="avatar"
              aria-label={session
                ? `Account — signed in as ${session.user?.email || "you"}`
                : "Account"}
              aria-expanded={accountOpen}
              onClick={() => setAccountOpen((o) => !o)}
            >
              {initials || (
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <circle cx="12" cy="8" r="4" />
                  <path d="M4 21c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5" />
                </svg>
              )}
            </button>
            {accountOpen && (
              <>
                <button
                  type="button"
                  className="popover-backdrop"
                  aria-hidden="true"
                  tabIndex={-1}
                  onClick={() => setAccountOpen(false)}
                />
                <div className="account-popover" role="dialog" aria-label="Account">
                  {session ? (
                    <AccountControl />
                  ) : (
                    <>
                      <p className="hint">
                        Sign in with the form on this page — one
                        form, no duplicates.
                      </p>
                      <button
                        type="button"
                        onClick={() => {
                          setAccountOpen(false);
                          document.querySelector(
                            ".empty-state input")?.focus();
                        }}
                      >
                        Go to sign-in
                      </button>
                    </>
                  )}
                  {session && (
                    <TutorialReplayButton disabled={Boolean(wsError) || !wsLoaded} onStart={() => setAccountOpen(false)} />
                  )}
                  {!AUTH_CONFIGURED && (
                    <p className="hint">
                      Accounts are not enabled on this deployment,
                      so subjects cannot be created or loaded here.
                    </p>
                  )}
                </div>
              </>
            )}
          </div>
        </header>

        {!wsLoaded ? (
          <div className="panes">
            <div className="pane-inner empty-state" aria-busy="true">
              <h2>{wsRetry > 0 || wsSlow ? "Waking StudyMind…" : "Loading your subjects…"}</h2>
              <p className="mode" role="status">
                {wsRetry > 0 || wsSlow
                  ? "The server may be waking up — retrying automatically for up to about 90 seconds. No need to tap anything."
                  : "Fetching your subjects from the server."}
              </p>
              <div className="shell-skeleton" aria-hidden="true">
                <span className="sk sk-chip" />
                <span className="sk sk-chip" />
                <span className="sk sk-line" />
                <span className="sk sk-line short" />
                <span className="sk sk-card" />
              </div>
            </div>
          </div>
        ) : wsError ? (
          <div className="panes">
            <div className="pane-inner empty-state">
              <h2>Could not load your subjects</h2>
              <p className="hint">{wsError}</p>
              <p className="hint">
                The backend may be waking up — wait a moment and
                try again.
              </p>
              <button
                type="button"
                onClick={() => {
                  setWsLoaded(false);
                  setWsError("");
                  setWsRetry(0);
                  setSessionTick((t) => t + 1);
                }}
              >
                Retry
              </button>
            </div>
          </div>
        ) : !active ? (
          <div className="panes">
            <div className="pane-inner empty-state">
              {session ? (
                <>
                  <h2>Create your first subject</h2>
                  <p className="hint">
                    Subjects hold your own material. Create one to
                    start uploading notes and asking questions.
                  </p>
                  <CreateSubjectForm onCreated={handleWorkspaceCreated} />
                </>
              ) : (
                <>
                  <h2>Sign in to StudyMind</h2>
                  <p className="hint">
                    Your subjects and material belong to your
                    account. Sign in to create a subject and start
                    studying.
                  </p>
                  {AUTH_CONFIGURED ? (
                    <AccountControl />
                  ) : (
                    <p className="hint">
                      Accounts are not enabled on this deployment,
                      so subjects cannot be created or loaded here.
                    </p>
                  )}
                </>
              )}
            </div>
          </div>
        ) : (
        <>
        {session && (
          <div className="add-subject-bar">
            <button
              type="button"
              className="text-link"
              data-tutorial="add-subject"
              aria-expanded={addOpen}
              onClick={() => setAddOpen((o) => !o)}
            >
              {addOpen ? "Cancel" : "+ Add subject"}
            </button>
            {" · "}
            <button
              type="button"
              className="text-link"
              aria-expanded={manageOpen}
              onClick={() => setManageOpen((o) => !o)}
            >
              {manageOpen ? "Close" : "Manage subject"}
            </button>
            {addOpen && (
              <CreateSubjectForm onCreated={handleWorkspaceCreated} />
            )}
            {manageOpen && activeWorkspace && (
              <ManageSubjectForm
                key={activeWorkspace.id}
                workspace={activeWorkspace}
                onRenamed={handleWorkspaceUpdated}
                onDeleted={handleWorkspaceDeleted}
              />
            )}
          </div>
        )}
        <div className="panes">
          <section className="pane pane-ask" hidden={tab !== "ask"} aria-label="Ask">
            <ChatPanel
              key={active}
              workspaceId={active}
              workspaceName={activeWorkspace?.name || "this subject"}
              workspaces={workspaces}
              active={active}
              onSelect={(id) => { setActive(id); setManageOpen(false); }}
              onDataChanged={bumpData}
              scrollRef={askScrollRef}
              subjectsLoading={!wsLoaded}
            />
          </section>
          <section
            className="pane"
            hidden={tab !== "material"}
            aria-label="Material"
            ref={materialPaneRef}
          >
            <div className="pane-inner">
              <GeneratePanel
                key={active}
                workspaceId={active}
                workspaces={workspaces}
                active={active}
                onSelect={(id) => { setActive(id); setManageOpen(false); }}
                onDataChanged={bumpData}
                subjectsLoading={!wsLoaded}
              />
            </div>
          </section>
          <section
            className="pane"
            hidden={tab !== "progress"}
            aria-label="Progress"
            ref={progressPaneRef}
          >
            <div className="pane-inner">
              <ProgressPanel
                key={active}
                workspaceId={active}
                workspace={activeWorkspace}
                onWorkspaceUpdated={handleWorkspaceUpdated}
                refreshKey={sessionTick + dataTick}
              />
            </div>
          </section>
        </div>
        </>
        )}
      </div>
    </div>
    </TutorialProvider>
  );
}
