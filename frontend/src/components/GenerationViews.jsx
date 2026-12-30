import { useState } from "react";
import {
  answerQuizQuestion, createQuizState, quizAttempted, quizScore,
} from "../generation";
import MarkdownText, { MarkdownInline } from "./MarkdownText";

// Structured renderers for generated study material. Raw JSON
// never reaches the screen; every shape was normalized in
// generation.js before it gets here.

export function SummaryView({ data }) {
  if (data.error) return <p className="account-error" role="alert">{data.error}</p>;
  if (data.empty) {
    return <p className="cap-note">No summary could be made yet — add material to this subject first.</p>;
  }
  return (
    <div className="gen-view" aria-label="Summary">
      <h3 className="gen-title">Summary</h3>
      <MarkdownText text={data.text} />
      {data.sources.length > 0 && (
        <p className="mode">From pages {data.sources.join(", ")} of your material.</p>
      )}
      {data.note && <p className="mode">{data.note}</p>}
    </div>
  );
}

export function FlashcardsView({ data }) {
  const [index, setIndex] = useState(0);
  const [flipped, setFlipped] = useState(false);
  // Session-only marks: they describe this sitting, nothing is
  // claimed saved. Spaced-review scheduling lives in Review due.
  const [marks, setMarks] = useState({});
  if (data.error) return <p className="account-error" role="alert">{data.error}</p>;
  if (data.empty) {
    return <p className="cap-note">No flashcards could be made yet — add material to this subject first.</p>;
  }
  const card = data.cards[Math.min(index, data.cards.length - 1)];
  const known = Object.values(marks).filter((m) => m === "known").length;
  const go = (next) => {
    setIndex(Math.max(0, Math.min(data.cards.length - 1, next)));
    setFlipped(false);
  };
  const mark = (value) => {
    setMarks((m) => ({ ...m, [index]: value }));
    if (index < data.cards.length - 1) go(index + 1);
  };
  return (
    <div className="gen-view" aria-label="Flashcards">
      <h3 className="gen-title">
        Flashcards <span className="mode">· card {index + 1} of {data.cards.length}
        {known > 0 ? ` · ${known} known this session` : ""}</span>
      </h3>
      <button
        type="button"
        className="flashcard gen-card"
        aria-label={flipped ? "Answer shown. Activate to see the question" : "Question shown. Activate to reveal the answer"}
        onClick={() => setFlipped(!flipped)}
      >
        <MarkdownText text={flipped ? card.back : card.front} />
        <p className="mode">{flipped ? "Tap to see the question" : "Tap to reveal the answer"}</p>
      </button>
      <div className="row gen-nav">
        <button type="button" disabled={index === 0} onClick={() => go(index - 1)}>Previous</button>
        <button type="button" disabled={index >= data.cards.length - 1} onClick={() => go(index + 1)}>Next</button>
      </div>
      {flipped && (
        <div className="row gen-nav">
          <button type="button" onClick={() => mark("learning")}>Still learning</button>
          <button type="button" onClick={() => mark("known")}>I know this</button>
        </div>
      )}
      <p className="mode">
        Cards are saved to this subject — scheduled review is under Review due.
        {data.note ? ` ${data.note}` : ""}
      </p>
    </div>
  );
}

export function QuizView({ data, onRetry }) {
  const [state, setState] = useState(() => createQuizState(data.questions));
  if (data.error) return <p className="account-error" role="alert">{data.error}</p>;
  if (data.empty) {
    return <p className="cap-note">No quiz questions could be made yet — add material to this subject first.</p>;
  }
  const score = quizScore(data.questions, state);
  return (
    <div className="gen-view" aria-label="Quiz">
      <h3 className="gen-title">
        Quiz <span className="mode">· {score.correct} correct of {score.answered} answered ({score.total} questions)</span>
      </h3>
      {data.questions.map((q, qi) => {
        const picked = state.answers[qi];
        const attempted = quizAttempted(picked);
        return (
          <fieldset key={qi} className="quiz-q">
            <legend>{qi + 1}. <MarkdownInline text={q.question} /></legend>
            {q.options.map((option, oi) => {
              const isCorrect = oi === q.correctIndex;
              const isPicked = oi === picked;
              const cls = attempted
                ? isCorrect ? "quiz-opt is-correct" : isPicked ? "quiz-opt is-wrong" : "quiz-opt"
                : "quiz-opt";
              return (
                <button
                  key={oi}
                  type="button"
                  className={cls}
                  aria-pressed={isPicked}
                  disabled={attempted}
                  onClick={() => setState((s) => answerQuizQuestion(s, qi, oi))}
                >
                  <MarkdownInline text={option} />
                  {attempted && isCorrect ? " ✓" : attempted && isPicked ? " ✗" : ""}
                </button>
              );
            })}
            {attempted && (
              <p className="mode" role="status">
                {picked === q.correctIndex
                  ? "Correct."
                  : `Not quite — the correct answer is “${q.options[q.correctIndex]}”.`}
              </p>
            )}
            {attempted && q.explanation && (
              <MarkdownText text={q.explanation} className="mode gen-explanation" />
            )}
          </fieldset>
        );
      })}
      {score.done && (
        <div className="quiz-score" role="status">
          <p>You scored {score.correct} of {score.total}.</p>
          <div className="row gen-nav">
            <button type="button" onClick={() => setState(createQuizState(data.questions))}>
              Try again
            </button>
            {onRetry && (
              <button type="button" onClick={onRetry}>New questions</button>
            )}
          </div>
        </div>
      )}
      {data.note && <p className="mode">{data.note}</p>}
    </div>
  );
}

export default function GenerationView({ data, onRetryQuiz }) {
  if (!data) return null;
  if (data.kind === "summary") return <SummaryView data={data} />;
  if (data.kind === "flashcards") return <FlashcardsView data={data} />;
  if (data.kind === "quiz") return <QuizView data={data} onRetry={onRetryQuiz} />;
  return <p className="account-error" role="alert">{data.error}</p>;
}
