import { useEffect, useState } from "react";
import AccountControl from "./AccountControl";
import { updateWorkspace } from "../api";

// Exam-date control for the active workspace (Batch 4, Runner-up 5).
// The date travels as the plain "YYYY-MM-DD" string the backend
// stores — the <input type="date"> value already has exactly that
// shape, and it is never routed through a Date object, so the day
// the user picked is the day that is saved, in every timezone.
function ExamDateControl({ workspace, onUpdated }) {
  const [value, setValue] = useState(workspace?.exam_date || "");
  const [failed, setFailed] = useState(false);

  useEffect(() => { setValue(workspace?.exam_date || ""); setFailed(false); },
            [workspace?.id, workspace?.exam_date]);

  if (!workspace) return null;

  const save = (examDate) => {
    updateWorkspace(workspace.id, { exam_date: examDate })
      .then((ws) => { setFailed(false); onUpdated?.(ws); })
      .catch(() => setFailed(true));
  };

  return (
    <div className="exam-date">
      <h2>Exam date</h2>
      <div className="row">
        <input
          type="date"
          aria-label={`Exam date for ${workspace.name}`}
          value={value}
          onChange={(e) => { setValue(e.target.value); if (e.target.value) save(e.target.value); }}
        />
        {workspace.exam_date && (
          <button onClick={() => { setValue(""); save(null); }}>Clear</button>
        )}
      </div>
      {failed && <p className="hint">Could not save the exam date — the backend could not be reached.</p>}
    </div>
  );
}

export default function Sidebar({ workspaces, active, onSelect, onWorkspaceUpdated }) {
  const activeWorkspace = workspaces.find((w) => w.id === active);
  return (
    <aside className="sidebar">
      <h1>StudyMind AI</h1>
      <p className="tagline">Answers with citations, from your own notes.</p>
      <h2>Subjects</h2>
      <ul>
        {workspaces.map((w) => (
          <li key={w.id}>
            <button className={w.id === active ? "active" : ""} onClick={() => onSelect(w.id)}>
              {w.name}
            </button>
          </li>
        ))}
      </ul>
      <ExamDateControl workspace={activeWorkspace} onUpdated={onWorkspaceUpdated} />
      <p className="hint">Upload a PDF, a Word or PowerPoint file, a text or Markdown file, or a photo of your handwritten notes, then ask a question. Photos and scanned pages are read with OCR. If the answer is not in your notes, StudyMind says so.</p>
      <AccountControl />
    </aside>
  );
}
