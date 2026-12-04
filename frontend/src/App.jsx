import { useEffect, useState } from "react";
import Sidebar from "./components/Sidebar";
import ChatPanel from "./components/ChatPanel";
import GeneratePanel from "./components/GeneratePanel";
import ProgressPanel from "./components/ProgressPanel";
import { getWorkspaces } from "./api";
import { onSessionChange } from "./auth";

const FALLBACK = [
  { id: "local-dsa", name: "Data Structures" },
  { id: "local-db", name: "Databases" },
  { id: "local-cloud", name: "Cloud" },
];

export default function App() {
  const [workspaces, setWorkspaces] = useState(FALLBACK);
  const [active, setActive] = useState(FALLBACK[0].id);
  // Bumped on sign in/out so the workspace list reloads scoped to
  // the new caller (their own + the shared legacy subjects).
  const [sessionTick, setSessionTick] = useState(0);

  useEffect(() => onSessionChange(() => setSessionTick((t) => t + 1)), []);

  useEffect(() => {
    getWorkspaces()
      .then((ws) => { if (ws.length) { setWorkspaces(ws); setActive(ws[0].id); } })
      .catch(() => {});
  }, [sessionTick]);

  // A workspace PATCH (today only the exam date uses it) returns the
  // updated workspace: swap it into the list, and bump the tick so
  // the Progress panel reloads and shows the new countdown.
  const handleWorkspaceUpdated = (updated) => {
    setWorkspaces((list) => list.map((w) => (w.id === updated.id ? updated : w)));
    setSessionTick((t) => t + 1);
  };

  return (
    <div className="layout">
      <Sidebar workspaces={workspaces} active={active} onSelect={setActive}
               onWorkspaceUpdated={handleWorkspaceUpdated} />
      <main>
        <ChatPanel workspaceId={active} />
        <GeneratePanel workspaceId={active} />
        <ProgressPanel workspaceId={active} refreshKey={sessionTick} />
      </main>
    </div>
  );
}
