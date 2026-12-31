import { useCallback, useEffect, useState } from "react";
import { getAnalytics, readableErrorMessage, updateWorkspace } from "../api";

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

// Weekday letter for a stored "YYYY-MM-DD" day. The weekday is
// computed in UTC from the split parts, so it names the same
// calendar day the backend counted, in every timezone.
const WEEKDAYS = ["S", "M", "T", "W", "T", "F", "S"];
function weekdayLetter(value) {
  const [y, m, d] = String(value).split("-").map(Number);
  if (!y || !m || !d) return "";
  return WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
}

// Exam-date control for the active workspace (Batch 4, Runner-up 5;
// moved from the old sidebar into the Progress tab by the redesign).
// The date travels as the plain "YYYY-MM-DD" string the backend
// stores — the <input type="date"> value already has exactly that
// shape, and it is never routed through a Date object, so the day
// the user picked is the day that is saved, in every timezone.
function ExamDateControl({ workspace, onUpdated }) {
  const [value, setValue] = useState(workspace?.exam_date || "");
  const [failed, setFailed] = useState("");
  const [saveState, setSaveState] = useState(""); // "", "saving", "saved"

  // Reset only when a different subject is shown. The exam_date
  // itself changing is usually our own save landing via
  // onUpdated — resetting saveState there wiped the "Saved"
  // indicator the moment it appeared.
  useEffect(() => {
    setValue(workspace?.exam_date || ""); setFailed("");
    setSaveState("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspace?.id]);

  // Keep the input in sync with the stored date (own save, or a
  // reload) without touching the Saved indicator.
  useEffect(() => {
    setValue(workspace?.exam_date || "");
  }, [workspace?.exam_date]);

  if (!workspace) return null;

  const save = (examDate) => {
    setSaveState("saving");
    updateWorkspace(workspace.id, { exam_date: examDate })
      .then((ws) => { setFailed(""); setSaveState("saved"); onUpdated?.(ws); })
      .catch((e) => {
        setSaveState("");
        setFailed(readableErrorMessage(e, "Could not save the exam date"));
      });
  };

  return (
    <div className="exam-date">
      <h2 className="sec-label">Exam date</h2>
      <div className="row">
        <input
          type="date"
          aria-label={`Exam date for ${workspace.name}`}
          value={value}
          onChange={(e) => { setValue(e.target.value); setSaveState(""); if (e.target.value) save(e.target.value); }}
        />
        {workspace.exam_date && (
          <button type="button" onClick={() => { setValue(""); setSaveState(""); save(null); }}>Clear</button>
        )}
      </div>
      {saveState === "saving" && <p className="mode" role="status">Saving…</p>}
      {saveState === "saved" && !failed && (
        <p className="mode" role="status">
          {workspace.exam_date
            ? `Saved — exam date is ${formatExamDate(workspace.exam_date)}.`
            : "Saved — exam date cleared."}
        </p>
      )}
      {failed && <p className="account-error" role="alert">{failed}</p>}
    </div>
  );
}

// The countdown is this tab's header (design spec: the dashboard
// demoted into the Progress tab, not a hero taxing every screen).
function CountdownHeader({ exam, workspaceName }) {
  if (!exam) {
    return (
      <div className="countdown">
        <p className="countdown-text">
          No exam date set for {workspaceName} yet. Set it below and
          the countdown will live here.
        </p>
      </div>
    );
  }
  if (exam.status === "passed") {
    return (
      <div className="countdown">
        <p className="countdown-text">
          Your {workspaceName} exam on {formatExamDate(exam.date)} has passed.
        </p>
      </div>
    );
  }
  return (
    <div className="countdown">
      <div className="days">
        {exam.days_left === 0 ? "Today" : `${exam.days_left} days`}
      </div>
      <p>
        until your {workspaceName} exam on {formatExamDate(exam.date)} ·{" "}
        {exam.due_now} card{exam.due_now === 1 ? "" : "s"} due now
      </p>
    </div>
  );
}

export default function ProgressPanel({
  workspaceId, workspace, onWorkspaceUpdated, refreshKey = 0,
}) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState("");

  const load = useCallback(() => {
    if (!workspaceId) return;
    getAnalytics(workspaceId)
      .then((d) => { setData(d); setFailed(""); })
      .catch((e) => setFailed(
        readableErrorMessage(e, "Progress is unavailable right now")));
  }, [workspaceId, refreshKey]);

  useEffect(() => { setData(null); setFailed(""); load(); }, [load]);

  if (failed) {
    return (
      <div className="progress">
        <p className="mode">{failed}</p>
        <div className="row">
          <button
            type="button"
            onClick={() => { setFailed(""); setData(null); load(); }}
          >
            Retry
          </button>
        </div>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="progress">
        <p className="mode">Loading…</p>
      </div>
    );
  }

  const week = (data.activity?.days || []).slice(-7);
  const max = Math.max(1, ...week.map((d) => d.cards_reviewed || 0));
  // Optional chaining throughout: a partial analytics payload
  // renders zeroes, never a white screen.
  const stats = [
    { label: "Due now", value: data.flashcards?.due_now ?? 0 },
    { label: "Reviewed", value: data.flashcards?.reviewed ?? 0 },
    { label: "Day streak", value: data.streak_days ?? 0 },
    { label: "Documents", value: data.totals?.documents ?? 0 },
    { label: "Chunks", value: data.totals?.chunks ?? 0 },
    { label: "Stored flashcards", value: data.flashcards?.total ?? 0 },
  ];

  return (
    <div className="progress">
      <CountdownHeader exam={data.exam} workspaceName={workspace?.name || "this subject"} />
      <div className="stats">
        {stats.map((s) => (
          <div className="stat" key={s.label}>
            <div className="n">{s.value}</div>
            <div className="l">{s.label}</div>
          </div>
        ))}
      </div>
      <div className="chart">
        <p className="sec-label">Reviews this week</p>
        <div className="bars" aria-label="Cards reviewed per day, last 7 days">
          {week.map((d) => (
            <div
              key={d.date}
              className={`bar${d.cards_reviewed === 0 ? " dim" : ""}`}
              style={{ height: `${Math.max(4, (d.cards_reviewed / max) * 100)}%` }}
              title={`${d.date}: ${d.cards_reviewed} card${d.cards_reviewed === 1 ? "" : "s"} reviewed`}
            />
          ))}
        </div>
        <div className="barlabels" aria-hidden="true">
          {week.map((d) => <span key={d.date}>{weekdayLetter(d.date)}</span>)}
        </div>
      </div>
      <p className="mode">
        Stored flashcards is the total saved for this subject.
        Generating the same count again reuses the saved deck, so
        the total does not grow until a new deck is generated.
      </p>
      {data.activity && (
        <p className="mode">
          Latest-review activity, last 7 days shown of the last 14 ({data.activity.timezone}). {data.activity.basis}
        </p>
      )}
      {data.quiz && !data.quiz.tracked && <p className="mode">{data.quiz.note}</p>}
      <ExamDateControl workspace={workspace} onUpdated={onWorkspaceUpdated} />
      <div className="row">
        <button type="button" onClick={load}>Refresh</button>
      </div>
    </div>
  );
}
