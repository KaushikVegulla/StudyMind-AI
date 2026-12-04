// Subject (workspace) picker as chips — sub-navigation inside the
// Ask and Material tabs, per the design spec (Material Design 3:
// navigation is for distinct pages; chips filter related content
// within a page). Single-select; the active workspace is shared App
// state, so picking a subject here changes it in every tab.
export default function SubjectChips({ workspaces, active, onSelect, loading }) {
  if (loading) {
    return (
      <div className="chips" role="group" aria-label="Subject">
        <button type="button" className="chip" disabled>
          Loading subjects…
        </button>
      </div>
    );
  }
  return (
    <div className="chips" role="group" aria-label="Subject">
      {workspaces.map((w) => (
        <button
          key={w.id}
          type="button"
          className="chip"
          aria-pressed={w.id === active}
          onClick={() => onSelect(w.id)}
        >
          {w.name}
        </button>
      ))}
    </div>
  );
}
