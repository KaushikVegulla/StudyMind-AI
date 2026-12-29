// Tutorial steps. Copy describes only what the signed-in user does
// with their own subjects and material — no built-in content of any
// kind is shown or promised. Targets are data-tutorial selectors.
export const TUTORIAL_COMPLETED_KEY = "studymind.tutorial.v1.completed";
export const TUTORIAL_PROMPTED_KEY = "studymind.tutorial.v1.prompted";

export const TUTORIAL_STEPS = [
  {
    id: "welcome",
    title: "Your material only",
    body: "StudyMind answers from notes you upload and cites the page. If it isn't in your notes, it says so.",
    target: '[data-tutorial="welcome"]',
  },
  {
    id: "create-subject",
    title: "Create a subject",
    body: "A subject is a folder for one course or topic. Name it something you study — then open it.",
    target: '[data-tutorial="create-subject"]',
    // Do-it-live: Next unlocks once a real subject exists, or the
    // user explicitly defers with "I'll do this later".
    requiresSubject: true,
  },
  {
    id: "add-notes",
    title: "Add notes",
    body: "Upload a PDF, a photo of notes, or paste a link. Everything you ask later uses this material. When you're ready, add a file here — you can also do it after this tour.",
    target: '[data-tutorial="add-notes"]',
  },
  {
    id: "ask",
    title: "Ask with citations",
    body: "Ask in your own words. Answers show citation cards so you can check the source. Later: generate study aids and track due cards under Material and Progress.",
    target: '[data-tutorial="ask"]',
  },
];

export function readFlag(storage, key) {
  try {
    return storage?.getItem(key) === "1";
  } catch {
    return false;
  }
}

export function writeFlag(storage, key) {
  try {
    storage?.setItem(key, "1");
  } catch {
    // Private mode / storage unavailable: the tour simply may
    // auto-show again next visit. Never break the app for this.
  }
}

// Auto-show only for a signed-in user with no subjects yet, once
// the subject list has loaded, and only until completed/skipped.
export function shouldAutoShow({ signedIn, workspaceCount, wsLoaded, completed }) {
  return Boolean(signedIn && wsLoaded && workspaceCount === 0 && !completed);
}

// Users who already have subjects get at most one soft prompt,
// never a forced tour.
export function shouldSoftPrompt({ signedIn, workspaceCount, wsLoaded, completed, prompted }) {
  return Boolean(
    signedIn && wsLoaded && workspaceCount >= 1 && !completed && !prompted,
  );
}
