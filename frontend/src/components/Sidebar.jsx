import AccountControl from "./AccountControl";

export default function Sidebar({ workspaces, active, onSelect }) {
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
      <p className="hint">Upload a PDF, a Word or PowerPoint file, a text or Markdown file, or a photo of your handwritten notes, then ask a question. Photos and scanned pages are read with OCR. If the answer is not in your notes, StudyMind says so.</p>
      <AccountControl />
    </aside>
  );
}
