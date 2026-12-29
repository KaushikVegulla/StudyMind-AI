import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  tutorialCompletedKey,
  TUTORIAL_STEPS,
  readFlag,
  shouldAutoShow,
  writeFlag,
} from "./steps.js";

test("auto-show only for signed-in, loaded, zero subjects, not completed", () => {
  const base = { signedIn: true, workspaceCount: 0, wsLoaded: true, completed: false };
  assert.equal(shouldAutoShow(base), true);
  assert.equal(shouldAutoShow({ ...base, signedIn: false }), false);
  assert.equal(shouldAutoShow({ ...base, workspaceCount: 1 }), false);
  assert.equal(shouldAutoShow({ ...base, wsLoaded: false }), false);
  assert.equal(shouldAutoShow({ ...base, completed: true }), false);
});

test("completion key is per user", () => {
  assert.equal(
    tutorialCompletedKey("abc"),
    "studymind.tutorial.v1.completed:abc",
  );
  assert.notEqual(tutorialCompletedKey("abc"), tutorialCompletedKey("xyz"));
});

test("skip/finish flag round-trips through storage", () => {
  const store = new Map();
  const storage = {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, v),
  };
  assert.equal(readFlag(storage, tutorialCompletedKey('user-1')), false);
  writeFlag(storage, tutorialCompletedKey('user-1'));
  assert.equal(readFlag(storage, tutorialCompletedKey('user-1')), true);
  // Storage failures never throw.
  const broken = {
    getItem: () => { throw new Error("denied"); },
    setItem: () => { throw new Error("denied"); },
  };
  assert.equal(readFlag(broken, tutorialCompletedKey('user-1')), false);
  writeFlag(broken, tutorialCompletedKey('user-1'));
});

test("four steps, data-tutorial targets, no built-in content in copy", () => {
  assert.equal(TUTORIAL_STEPS.length, 4);
  for (const step of TUTORIAL_STEPS) {
    assert.ok(step.target.split(", ").every((s) => /^\[data-tutorial="[a-z-]+"\]$/.test(s)));
  }
  const copy = TUTORIAL_STEPS.map((s) => `${s.title} ${s.body}`).join(" ");
  assert.doesNotMatch(copy, /sample|demo|example subject|try asking/i);
  const source = readFileSync(new URL("./steps.js", import.meta.url), "utf8");
  assert.doesNotMatch(source, /local-(dsa|db|cloud)/);
});
