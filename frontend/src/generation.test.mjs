import assert from "node:assert/strict";
import test from "node:test";
import {
  answerQuizQuestion, createQuizState, isRefusal, nextGenerationKey,
  normalizeFlashcards, normalizeGeneration, normalizeQuiz,
  normalizeSummary, quizAttempted, quizScore, visibleCitations,
} from "./generation.js";
import { generateBody } from "./api.js";

test("summary normalizes llm and scaffold shapes, hides mode names", () => {
  const a = normalizeSummary({ summary: "One.\n\nTwo.", mode: "llm", sources: [1, 1, 2] });
  assert.deepEqual(a.paragraphs, ["One.", "Two."]);
  assert.deepEqual(a.sources, [1, 2]);
  assert.equal(a.note, "");
  const b = normalizeSummary({ summary: "Text", mode: "extractive_scaffold" });
  assert.match(b.note, /directly from sentences/);
  assert.equal(normalizeSummary({ summary: "" }).empty, true);
  assert.equal(normalizeSummary({ detail: "No material" }).error, "No material");
  assert.equal(normalizeSummary(null).empty, true);
});

test("flashcards filter malformed cards and accept alt keys", () => {
  const r = normalizeFlashcards({ flashcards: [
    { id: "1", front: "Q", back: "A" },
    { question: "Q2", answer: "A2" },
    { front: "", back: "x" }, null, "junk",
  ], mode: "llm" });
  assert.equal(r.cards.length, 2);
  assert.equal(r.cards[1].front, "Q2");
  const fresh = normalizeFlashcards({ flashcards: [{ front: "Q", back: "A" }], cached: false });
  assert.equal(fresh.cached, false);
  assert.match(fresh.note, /New deck saved/);
  const reused = normalizeFlashcards({ flashcards: [{ front: "Q", back: "A" }], cached: true });
  assert.equal(reused.cached, true);
  assert.match(reused.note, /Saved deck reused/);
  assert.match(reused.note, /stored total is unchanged/);
  assert.equal(normalizeFlashcards({ flashcards: [] }).empty, true);
  assert.equal(normalizeFlashcards({ error: "boom" }).error, "boom");
});

test("quiz resolves answer text and correct_index, drops unanswerable", () => {
  const r = normalizeQuiz({ quiz: [
    { question: "Q1", options: ["a", "b"], answer: "b" },
    { question: "Q2", options: ["a", "b", "c", "d"], correct_index: 0, explanation: "why" },
    { question: "Q3", options: ["a"], answer: "missing" },
    { question: "", options: ["a"], answer: "a" },
  ] });
  assert.equal(r.questions.length, 2);
  assert.equal(r.questions[0].correctIndex, 1);
  assert.equal(r.questions[1].explanation, "why");
  // Scaffold single-option items stay attemptable.
  const s = normalizeQuiz({ quiz: [{ question: "Which is correct?", options: ["stmt"], answer: "stmt", note: "Scaffold" }] });
  assert.equal(s.questions.length, 1);
});

test("quiz state locks first attempt and scores", () => {
  const qs = normalizeQuiz({ quiz: [
    { question: "Q1", options: ["a", "b"], answer: "a" },
    { question: "Q2", options: ["a", "b"], answer: "b" },
  ] }).questions;
  let st = createQuizState(qs);
  st = answerQuizQuestion(st, 0, 1);
  st = answerQuizQuestion(st, 0, 0); // locked, ignored
  assert.deepEqual(quizScore(qs, st), { answered: 1, correct: 0, total: 2, done: false });
  st = answerQuizQuestion(st, 1, 1);
  assert.deepEqual(quizScore(qs, st), { answered: 2, correct: 1, total: 2, done: true });
});

test("generation key is monotonic, so each result remounts fresh", () => {
  let key = 0;
  const seen = [key];
  for (let i = 0; i < 5; i += 1) { key = nextGenerationKey(key); seen.push(key); }
  assert.deepEqual(seen, [0, 1, 2, 3, 4, 5]);
  assert.equal(nextGenerationKey(undefined), 1);
});

test("missing quiz answer slots are unattempted, never locked or scored", () => {
  assert.equal(quizAttempted(undefined), false);
  assert.equal(quizAttempted(null), false);
  assert.equal(quizAttempted(0), true);
  const qs = normalizeQuiz({ quiz: [
    { question: "Q1", options: ["a", "b"], answer: "a" },
    { question: "Q2", options: ["a", "b"], answer: "b" },
  ] }).questions;
  // State sized for a shorter previous quiz: slot 1 is undefined.
  let st = { answers: [0] };
  assert.deepEqual(quizScore(qs, st), { answered: 1, correct: 1, total: 2, done: false });
  st = answerQuizQuestion(st, 1, 1);
  assert.deepEqual(quizScore(qs, st), { answered: 2, correct: 2, total: 2, done: true });
});

test("generate body carries force only when asked (New questions)", () => {
  assert.deepEqual(generateBody("ws1", 5), { workspace_id: "ws1", count: 5, force: false });
  assert.deepEqual(
    generateBody("ws1", 5, { force: true }),
    { workspace_id: "ws1", count: 5, force: true });
});

test("refusals hide citations, answers keep them", () => {
  const refusal = { answer: "I could not find this in your uploaded material.", mode: "llm", citations: [{ document: "d" }] };
  assert.equal(isRefusal(refusal), true);
  assert.deepEqual(visibleCitations(refusal), []);
  assert.equal(isRefusal({ answer: "x", mode: "no_match" }), true);
  const ok = { answer: "Because…", mode: "llm", citations: [{ document: "d" }] };
  assert.equal(visibleCitations(ok).length, 1);
});

test("unknown generation kind is a readable error, never raw data", () => {
  assert.match(normalizeGeneration("nope", { a: 1 }).error, /could not be shown/);
});
