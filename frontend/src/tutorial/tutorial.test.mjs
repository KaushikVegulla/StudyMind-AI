import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  TUTORIAL_COMPLETED_KEY,
  TUTORIAL_STEPS,
  readFlag,
  shouldAutoShow,
  shouldSoftPrompt,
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

test("soft prompt at most once for users who already have subjects", () => {
  const base = {
    signedIn: true, workspaceCount: 2, wsLoaded: true,
    completed: false, prompted: false,
  };
  assert.equal(shouldSoftPrompt(base), true);
  assert.equal(shouldSoftPrompt({ ...base, prompted: true }), false);
  assert.equal(shouldSoftPrompt({ ...base, workspaceCount: 0 }), false);
  assert.equal(shouldSoftPrompt({ ...base, signedIn: false }), false);
});

test("skip/finish flag round-trips through storage", () => {
  const store = new Map();
  const storage = {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => store.set(k, v),
  };
  assert.equal(readFlag(storage, TUTORIAL_COMPLETED_KEY), false);
  writeFlag(storage, TUTORIAL_COMPLETED_KEY);
  assert.equal(readFlag(storage, TUTORIAL_COMPLETED_KEY), true);
  // Storage failures never throw.
  const broken = {
    getItem: () => { throw new Error("denied"); },
    setItem: () => { throw new Error("denied"); },
  };
  assert.equal(readFlag(broken, TUTORIAL_COMPLETED_KEY), false);
  writeFlag(broken, TUTORIAL_COMPLETED_KEY);
});

test("four steps, data-tutorial targets, no built-in content in copy", () => {
  assert.equal(TUTORIAL_STEPS.length, 4);
  for (const step of TUTORIAL_STEPS) {
    assert.match(step.target, /^\[data-tutorial="[a-z-]+"\]$/);
  }
  const copy = TUTORIAL_STEPS.map((s) => `${s.title} ${s.body}`).join(" ");
  assert.doesNotMatch(copy, /sample|demo|example subject|try asking/i);
  const source = readFileSync(new URL("./steps.js", import.meta.url), "utf8");
  assert.doesNotMatch(source, /local-(dsa|db|cloud)/);
});
