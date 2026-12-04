import { useEffect, useRef, useState } from "react";
import ChatPanel from "./components/ChatPanel";
import GeneratePanel from "./components/GeneratePanel";
import ProgressPanel from "./components/ProgressPanel";
import AccountControl from "./components/AccountControl";
import { getAnalytics, getWorkspaces } from "./api";
import { AUTH_CONFIGURED, getSession, onSessionChange } from "./auth";

const FALLBACK = [
  { id: "local-dsa", name: "Data Structures" },
  { id: "local-db", name: "Databases" },
  { id: "local-cloud", name: "Cloud" },
];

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

export default function App() {
  const [workspaces, setWorkspaces] = useState(FALLBACK);
  const [active, setActive] = useState(FALLBACK[0].id);
  // Bumped on sign in/out so the workspace list reloads scoped to
  // the new caller (their own + the shared legacy subjects).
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
  // False until the first workspace fetch settles: until then the
  // FALLBACK subjects are only a guess, so the chips show a loading
  // placeholder instead of subjects that may not exist.
  const [wsLoaded, setWsLoaded] = useState(false);

  const askScrollRef = useRef(null);
  const materialPaneRef = useRef(null);
  const progressPaneRef = useRef(null);

  useEffect(() => onSessionChange((s) => {
    setSession(s);
    setSessionTick((t) => t + 1);
  }), []);

  useEffect(() => {
    getWorkspaces()
      .then((ws) => {
        setWsLoaded(true);
        if (ws.length) { setWorkspaces(ws); setActive(ws[0].id); }
      })
      .catch(() => setWsLoaded(true));
  }, [sessionTick]);

  useEffect(() => {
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
    setSessionTick((t) => t + 1);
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
          <div className="logo">Study<span>Mind</span></div>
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
                  <AccountControl />
                  {!AUTH_CONFIGURED && (
                    <p className="hint">
                      Accounts are not enabled on this deployment —
                      StudyMind is working anonymously, as before.
                    </p>
                  )}
                </div>
              </>
            )}
          </div>
        </header>

        <div className="panes">
          <section className="pane pane-ask" hidden={tab !== "ask"} aria-label="Ask">
            <ChatPanel
              workspaceId={active}
              workspaceName={activeWorkspace?.name || "this subject"}
              workspaces={workspaces}
              active={active}
              onSelect={setActive}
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
                workspaceId={active}
                workspaces={workspaces}
                active={active}
                onSelect={setActive}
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
                workspaceId={active}
                workspace={activeWorkspace}
                onWorkspaceUpdated={handleWorkspaceUpdated}
                refreshKey={sessionTick + dataTick}
              />
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
