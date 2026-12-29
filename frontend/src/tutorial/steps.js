// Tutorial steps. Copy describes only what the signed-in user does
// with their own subjects and material — no built-in content of any
// kind is shown or promised. Targets are data-tutorial selectors.
// Completion is per user, so a shared device does not hide the
// tour from the next account that signs in on it.
export function tutorialCompletedKey(userId) {
  return `studymind.tutorial.v1.completed:${userId}`;
}

export const TUTORIAL_STEPS = [
  {
    id: "welcome",
    title: "Your material only",
    body: "StudyMind answers only from notes you upload, and cites the document and page. If it isn't in your notes, it says so.",
    target: '[data-tutorial="welcome"]',
  },
  {
    id: "create-subject",
    title: "Create a subject",
    body: "Subjects keep each course's notes, questions and flashcards separate. Enter a name for something you study — the next step opens automatically.",
    // Empty state spotlights the form itself; on replay with
    // subjects already present it spotlights "+ Add subject" and
    // Next is already unlocked — never a dummy subject.
    target: '[data-tutorial="create-subject"], [data-tutorial="add-subject"]',
    // Do-it-live: Next unlocks once a real subject exists and the
    // tour auto-advances; Skip tour is the only deferral exit.
    requiresSubject: true,
  },
  {
    id: "add-notes",
    title: "Add your notes",
    body: "Add a PDF, Word or PowerPoint file, text, a photo of handwritten notes, or a web / YouTube link. It becomes searchable and citable. You can also do this after the tour.",
    target: '[data-tutorial="add-notes"]',
  },
  {
    id: "ask",
    title: "Ask with citations",
    body: "Ask in your own words. Answers come with source cards you can verify page by page. Later: generate study aids and track due cards under Material and Progress.",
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
