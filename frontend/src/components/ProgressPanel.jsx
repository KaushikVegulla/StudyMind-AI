import { useCallback, useEffect, useState } from "react";
import { getAnalytics } from "../api";

// Progress overview for the active workspace (Batch 4, Gap 3).
// Every number comes from GET /api/analytics/overview — stored data
// only. The activity series counts cards by their latest review day
// (last_review_at, UTC); the backend response carries that basis
// label and the panel shows it verbatim rather than implying a
// fuller review history than the app records.
// "2026-12-12" -> "12 Dec 2026" by splitting the stored string.
// Deliberately NOT new Date(value): an ISO date-only string parses
// as UTC midnight, and rendering it in a timezone behind UTC would
// show the previous day. The stored value is a plain calendar date
// and is formatted as one.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function formatExamDate(value) {
  const [y, m, d] = String(value).split("-").map(Number);
  if (!y || !m || !d) return value;
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

function ExamLine({ exam }) {
  if (!exam) return null;
  if (exam.status === "passed") {
    return <p className="mode">Exam date has passed ({formatExamDate(exam.date)}).</p>;
  }
  const when = exam.days_left === 0
    ? "today"
    : `${exam.days_left} day${exam.days_left === 1 ? "" : "s"} left`;
  return (
    <p className="mode">
      Exam on {formatExamDate(exam.date)} — {when} · {exam.due_now} card{exam.due_now === 1 ? "" : "s"} due
    </p>
  );
}

export default function ProgressPanel({ workspaceId, refreshKey = 0 }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(() => {
    if (!workspaceId) return;
    getAnalytics(workspaceId)
      .then((d) => { setData(d); setFailed(false); })
      .catch(() => setFailed(true));
  }, [workspaceId, refreshKey]);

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
      <ExamLine exam={data.exam} />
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
