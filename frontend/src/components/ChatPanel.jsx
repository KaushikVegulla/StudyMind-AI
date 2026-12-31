import { useRef, useState } from "react";
import { askQuestion, generate, readableErrorMessage } from "../api";
import { visibleCitations } from "../generation";
import CitationCard from "./CitationCard";
import MarkdownText from "./MarkdownText";
import SubjectChips from "./SubjectChips";

// Suggested prompts are generic templates filled with the subject
// name only — they never claim to know what is inside the notes.
const PROMPT_TEMPLATES = [
  (name) => `What are the most important concepts in ${name}?`,
  (name) => `Explain a difficult topic in ${name} with an example`,
  (name) => `Summarise my ${name} notes`,
];

export default function ChatPanel({
  workspaceId, workspaceName, workspaces, active, onSelect,
  onDataChanged, scrollRef, subjectsLoading,
}) {
  const [question, setQuestion] = useState("");
  const [style, setStyle] = useState("standard");
  const [hyde, setHyde] = useState(false);
  // Session conversation thread: every question and answer this
  // sitting, oldest first. Server history is a later wave.
  const [thread, setThread] = useState([]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [makingCards, setMakingCards] = useState(false);
  const [cardCount, setCardCount] = useState(5);
  const inputRef = useRef(null);

  async function submitQuestion(text) {
    const asked = text.trim();
    if (!asked || busy) return;
    setBusy(true);
    setNote("");
    setQuestion("");
    const id = Date.now() + Math.random();
    setThread((t) => [...t, { id, question: asked, pending: true }]);
    try {
      const result = await askQuestion(asked, workspaceId, style, hyde);
      setThread((t) => t.map((m) => (m.id === id
        ? { id, question: asked, result } : m)));
    } catch (err) {
      const message = readableErrorMessage(err, "Could not get an answer");
      setThread((t) => t.map((m) => (m.id === id
        ? { id, question: asked, error: message } : m)));
    } finally {
      setBusy(false);
      inputRef.current?.focus();
    }
  }

  function submit(e) {
    e.preventDefault();
    submitQuestion(question);
  }

  // Suggestion chips send immediately — filling the box without
  // sending read as a broken button in live checks.
  function usePrompt(text) {
    if (!busy) submitQuestion(text);
  }

  // Follow-up action under an answer: generate a flashcard deck
  // from the workspace material. The cards are saved server-side
  // and studied under Material → Review due.
  async function makeFlashcards() {
    if (makingCards) return;
    setMakingCards(true);
    setNote("Generating flashcards…");
    try {
      const r = await generate("flashcards", workspaceId, cardCount);
      const n = Array.isArray(r?.flashcards) ? r.flashcards.length : 0;
      setNote(r?.cached
        ? `Saved deck reused (${n} cards already stored) — your stored total is unchanged. Review under Material → Review due.`
        : `${n} new flashcards saved — find them under Material → Review due.`);
      onDataChanged?.();
    } catch (err) {
      setNote(readableErrorMessage(err, "Could not generate flashcards"));
    } finally {
      setMakingCards(false);
    }
  }

  const prompts = PROMPT_TEMPLATES.map((fn) => fn(workspaceName));

  return (
    <div className="ask">
      <div className="ask-scroll" ref={scrollRef}>
        <div className="pane-inner">
          <SubjectChips workspaces={workspaces} active={active} onSelect={onSelect} loading={subjectsLoading} />
          <p className="cap-note">
            I answer from <b>your {workspaceName} materials</b> and cite
            the page. If it isn't in your notes, I'll say so.
          </p>
          <div className="prompt-row">
            {prompts.map((p) => (
              <button key={p} type="button" className="prompt" disabled={busy}
                aria-label={`Ask: ${p}`} onClick={() => usePrompt(p)}>
                {p}
              </button>
            ))}
          </div>
          {thread.map((m) => (
            <div key={m.id} className="thread-item">
              <p className="thread-q">{m.question}</p>
              {m.pending && <p className="mode" role="status">Searching your notes…</p>}
              {m.error && <p className="account-error" role="alert">{m.error}</p>}
              {m.result && (
                <div className="answer">
                  <MarkdownText text={m.result.answer} className="answer-text" />
                  {visibleCitations(m.result).map((c, i) => (
                    <CitationCard key={i} citation={c} />
                  ))}
                </div>
              )}
            </div>
          ))}
          {thread.length > 0 && !busy && (
            <div className="followups">
              <label>
                Cards
                <select
                  value={cardCount}
                  disabled={makingCards}
                  onChange={(e) => setCardCount(Number(e.target.value))}
                  aria-label="Number of flashcards to generate"
                >
                  {[5, 10, 15, 20].map((n) => (
                    <option key={n} value={n}>{n}</option>
                  ))}
                </select>
              </label>
              <button type="button" disabled={makingCards} onClick={makeFlashcards}>
                {makingCards ? "Generating…" : "Make flashcards"}
              </button>
            </div>
          )}
          {note && <p className="mode" role="status">{note}</p>}
        </div>
      </div>
      <form className="composer" data-tutorial="ask" onSubmit={submit}>
        <div className="composer-row">
          <input
            ref={inputRef}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask your notes…"
            aria-label="Ask your notes"
          />
          <button type="submit" className="askbtn" disabled={busy}>
            {busy ? "Searching…" : "Ask"}
          </button>
        </div>
        <div className="composer-opts">
          <label>
            Style
            <select
              value={style}
              onChange={(e) => setStyle(e.target.value)}
              title="Answer style"
            >
              <option value="concise">Concise</option>
              <option value="standard">Standard</option>
              <option value="exam">Exam</option>
              <option value="socratic">Socratic tutor</option>
            </select>
          </label>
          <span aria-hidden="true">·</span>
          <label title="Search by meaning as well as keywords">
            <input
              type="checkbox"
              checked={hyde}
              onChange={(e) => setHyde(e.target.checked)}
            /> Deep search
          </label>
        </div>
      </form>
    </div>
  );
}
