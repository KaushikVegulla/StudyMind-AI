// Pure normalizers for generation responses. The backend returns
// structured payloads ({summary}, {flashcards:[{front,back}]},
// {quiz:[{question,options,answer,correct_index}]}), but older or
// partial shapes must degrade to readable UI, never raw JSON.

function asText(v) {
  return typeof v === "string" ? v.trim() : "";
}

function errorOf(r) {
  if (!r || typeof r !== "object") return "";
  if (typeof r.detail === "string") return r.detail;
  if (typeof r.error === "string") return r.error;
  return "";
}

// Student-facing note for how the content was made; internal mode
// names never reach the screen.
export function modeNote(mode) {
  if (mode === "extractive_scaffold") {
    return "Built directly from sentences in your material.";
  }
  return "";
}

export function normalizeSummary(r) {
  const error = errorOf(r);
  if (error) return { kind: "summary", error };
  const text = asText(r?.summary) || asText(r?.text) || asText(r);
  const sources = Array.isArray(r?.sources)
    ? [...new Set(r.sources.filter((p) => Number.isFinite(p)))]
    : [];
  return {
    kind: "summary",
    text,
    paragraphs: text ? text.split(/\n{2,}/).map((p) => p.trim()).filter(Boolean) : [],
    sources,
    note: modeNote(r?.mode),
    empty: !text,
  };
}

export function normalizeFlashcards(r) {
  const error = errorOf(r);
  if (error) return { kind: "flashcards", error, cards: [] };
  const raw = Array.isArray(r?.flashcards) ? r.flashcards
    : Array.isArray(r?.cards) ? r.cards
    : Array.isArray(r) ? r : [];
  const cards = raw
    .map((c) => ({
      id: c?.id ?? null,
      front: asText(c?.front) || asText(c?.question),
      back: asText(c?.back) || asText(c?.answer),
    }))
    .filter((c) => c.front && c.back);
  // cached=true: the backend reused the saved deck for this
  // count instead of generating (and storing) new cards, so the
  // stored total does not grow. Say so; never imply new cards.
  const cached = r?.cached === true;
  const cacheNote = cards.length === 0 ? ""
    : cached
      ? "Saved deck reused — these cards were already stored, so your stored total is unchanged."
      : "New deck saved to this subject.";
  const note = [modeNote(r?.mode), cacheNote].filter(Boolean).join(" ");
  return { kind: "flashcards", cards, cached, note, empty: cards.length === 0 };
}

export function normalizeQuiz(r) {
  const error = errorOf(r);
  if (error) return { kind: "quiz", error, questions: [] };
  const raw = Array.isArray(r?.quiz) ? r.quiz
    : Array.isArray(r?.questions) ? r.questions
    : Array.isArray(r) ? r : [];
  const questions = [];
  for (const q of raw) {
    const question = asText(q?.question);
    const options = (Array.isArray(q?.options) ? q.options : [])
      .map(asText).filter(Boolean);
    if (!question || options.length === 0) continue;
    let correctIndex = Number.isInteger(q?.correct_index)
      && q.correct_index >= 0 && q.correct_index < options.length
      ? q.correct_index : -1;
    if (correctIndex < 0 && asText(q?.answer)) {
      correctIndex = options.findIndex((o) => o === asText(q.answer));
    }
    if (correctIndex < 0) continue;
    questions.push({
      question,
      options,
      correctIndex,
      explanation: asText(q?.explanation),
    });
  }
  return { kind: "quiz", questions, note: modeNote(r?.mode), empty: questions.length === 0 };
}

export function normalizeGeneration(kind, r) {
  if (kind === "summary") return normalizeSummary(r);
  if (kind === "flashcards") return normalizeFlashcards(r);
  if (kind === "quiz") return normalizeQuiz(r);
  return { kind, error: "That result could not be shown. Please try again." };
}

// --- quiz session state (pure) ---
// Monotonic key for one generation result: bumping it remounts
// the view, so quiz answers / flashcard position from a previous
// generation can never render under new questions or cards.
export function nextGenerationKey(key) {
  return (Number.isInteger(key) ? key : 0) + 1;
}

// A missing slot (undefined, e.g. state sized for a shorter
// previous quiz) is unattempted, exactly like an explicit null.
export function quizAttempted(picked) {
  return picked != null;
}

export function createQuizState(questions) {
  return { answers: Array(questions.length).fill(null) };
}

export function answerQuizQuestion(state, index, optionIndex) {
  if (quizAttempted(state.answers[index])) return state; // first attempt locks
  const answers = [...state.answers];
  answers[index] = optionIndex;
  return { answers };
}

export function quizScore(questions, state) {
  let answered = 0;
  let correct = 0;
  questions.forEach((q, i) => {
    if (quizAttempted(state.answers[i])) {
      answered += 1;
      if (state.answers[i] === q.correctIndex) correct += 1;
    }
  });
  return { answered, correct, total: questions.length, done: answered === questions.length && questions.length > 0 };
}

// --- chat helpers (pure) ---
// A refusal must not carry citation cards: if the answer says the
// material does not cover it, sources underneath contradict it.
export function isRefusal(result) {
  if (!result) return false;
  if (result.mode === "no_match") return true;
  return /^I could not find this in your uploaded material/i
    .test(asText(result.answer));
}

export function visibleCitations(result) {
  if (!result || isRefusal(result)) return [];
  return Array.isArray(result.citations) ? result.citations : [];
}
