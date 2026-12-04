import { useCallback, useEffect, useState } from "react";
import { getAnalytics } from "../api";

// Progress overview for the active workspace (Batch 4, Gap 3).
// Every number comes from GET /api/analytics/overview — stored data
// only. The activity series counts cards by their latest review day
// (last_review_at, UTC); the backend response carries that basis
// label and the panel shows it verbatim rather than implying a
// fuller review history than the app records.
export default function ProgressPanel({ workspaceId }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(() => {
    if (!workspaceId) return;
    getAnalytics(workspaceId)
      .then((d) => { setData(d); setFailed(false); })
      .catch(() => setFailed(true));
  }, [workspaceId]);

  useEffect(() => { setData(null); load(); }, [load]);

  if (failed) {
    return (
      <section className="panel">
        <h2>Progress</h2>
        <p className="mode">Progress is unavailable right now — the backend could not be reached.</p>
      </section>
    );
  }
  if (!data) {
    return (
      <section className="panel">
        <h2>Progress</h2>
        <p className="mode">Loading…</p>
      </section>
    );
  }

  const days = data.activity?.days || [];
  const max = Math.max(1, ...days.map((d) => d.cards_reviewed));
  const stats = [
    { label: "Documents", value: data.totals.documents },
    { label: "Chunks", value: data.totals.chunks },
    { label: "Flashcards", value: data.flashcards.total },
    { label: "Due now", value: data.flashcards.due_now },
    { label: "Reviewed", value: data.flashcards.reviewed },
    { label: "Day streak", value: data.streak_days },
  ];

  return (
    <section className="panel">
      <h2>Progress</h2>
      <div className="stats">
        {stats.map((s) => (
          <div className="stat" key={s.label}>
            <b>{s.value}</b>
            <span className="mode">{s.label}</span>
          </div>
        ))}
      </div>
      <div className="bars" aria-label="Cards reviewed per day, last 14 days">
        {days.map((d) => (
          <div
            key={d.date}
            className="bar"
            style={{ height: `${Math.max(4, (d.cards_reviewed / max) * 44)}px` }}
            title={`${d.date}: ${d.cards_reviewed} card${d.cards_reviewed === 1 ? "" : "s"} reviewed`}
          />
        ))}
      </div>
      <p className="mode">
        Latest-review activity, last 14 days ({data.activity.timezone}). {data.activity.basis}
      </p>
      {data.quiz && !data.quiz.tracked && <p className="mode">{data.quiz.note}</p>}
      <div className="row">
        <button onClick={load}>Refresh</button>
      </div>
    </section>
  );
}
