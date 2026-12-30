import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import TutorialOverlay from "./TutorialOverlay";
import {
  TUTORIAL_STEPS,
  readFlag,
  shouldAutoShow,
  tutorialCompletedKey,
  writeFlag,
} from "./steps";

const TutorialContext = createContext({ startTutorial: () => {} });

export function useTutorial() {
  return useContext(TutorialContext);
}

// Replay control for the account popover / header. Closes the
// popover first (via onStart) so it never covers the spotlight.
export function TutorialReplayButton({ onStart, disabled = false }) {
  const { startTutorial } = useTutorial();
  return (
    <button
      type="button"
      className="text-link tutorial-replay"
      disabled={disabled}
      title={disabled ? "Available once your subjects load" : undefined}
      onClick={() => {
        onStart?.();
        startTutorial();
      }}
    >
      Tutorial
    </button>
  );
}

// Owns tour state. Auto-shows once for a signed-in user with no
// subjects (gate: session && wsLoaded && !wsError && zero
// subjects — App folds !wsError into wsLoaded). Never for
// anonymous visitors, never forced on users who already have
// subjects. Completion is a per-user localStorage flag for v1;
// sign-out does not clear it, and signing out mid-tour closes
// the tour without completing it.
export default function TutorialProvider({
  signedIn,
  userId,
  workspaceCount,
  wsLoaded,
  onPrepareStep,
  children,
}) {
  const [open, setOpen] = useState(false);
  const [stepIndex, setStepIndex] = useState(0);
  // Keyed by user so a stale flag from the previous account can
  // never gate (or un-gate) the next account's auto-show.
  const [completedState, setCompletedState] = useState({
    userId: null,
    value: false,
  });
  const completed = completedState.userId === userId && completedState.value;
  const startedWithZeroRef = useRef(false);
  const returnFocusRef = useRef(null);
  const autoShownForRef = useRef(null);
  const openForRef = useRef(null);

  const step = TUTORIAL_STEPS[stepIndex];

  // Completion belongs to the signed-in user, not the browser.
  useEffect(() => {
    setCompletedState({
      userId,
      value: userId
        ? readFlag(window.localStorage, tutorialCompletedKey(userId))
        : false,
    });
  }, [userId]);

  const startTutorial = useCallback(() => {
    returnFocusRef.current = document.activeElement;
    startedWithZeroRef.current = workspaceCount === 0;
    openForRef.current = userId;
    setStepIndex(0);
    setOpen(true);
  }, [workspaceCount, userId]);

  const close = useCallback((markCompleted) => {
    if (markCompleted && userId) {
      writeFlag(window.localStorage, tutorialCompletedKey(userId));
      setCompletedState({ userId, value: true });
    }
    setOpen(false);
    openForRef.current = null;
    // The replay button unmounts with its popover; fall back to
    // the account avatar so focus is never dropped to <body>.
    const restore = returnFocusRef.current?.isConnected
      ? returnFocusRef.current
      : document.querySelector(".avatar");
    restore?.focus?.({ preventScroll: true });
  }, [userId]);

  // Auto-show once per user when the gate is met.
  useEffect(() => {
    if (open || !userId || autoShownForRef.current === userId) return;
    // Read the flag synchronously: the completed state is set in
    // an effect, so on the commit where userId first appears it
    // still reads false and a returning zero-subject user who
    // already finished the tour would see it flash open.
    const alreadyCompleted = readFlag(
      window.localStorage,
      tutorialCompletedKey(userId),
    );
    if (alreadyCompleted !== completed) {
      setCompletedState({ userId, value: alreadyCompleted });
    }
    if (shouldAutoShow({
      signedIn,
      workspaceCount,
      wsLoaded,
      completed: alreadyCompleted,
    })) {
      autoShownForRef.current = userId;
      startTutorial();
    }
  }, [signedIn, userId, workspaceCount, wsLoaded, completed, open, startTutorial]);

  // Sign-out (or account switch) mid-tour: unmount without
  // writing completion for either account.
  useEffect(() => {
    if (open && (!signedIn || openForRef.current !== userId)) {
      setOpen(false);
      openForRef.current = null;
    }
  }, [signedIn, userId, open]);

  // Let the app prepare the surface a step spotlights (switch tab,
  // collapse the add-subject form) before it is measured.
  useEffect(() => {
    if (open) onPrepareStep?.(step.id);
  }, [open, step.id, onPrepareStep]);

  // Do-it-live: creating the first subject during the create step
  // advances to Add notes (whose prepare step selects Material).
  // The panes are unmounted while there is no active subject, so
  // there is no "later" path into steps 3-4 — Skip exits instead.
  useEffect(() => {
    if (
      open
      && step.id === "create-subject"
      && startedWithZeroRef.current
      && workspaceCount >= 1
    ) {
      const t = setTimeout(() => {
        // One-shot: clearing the flag stops Back from step 3
        // re-entering this effect and bouncing forward again.
        startedWithZeroRef.current = false;
        setStepIndex((i) => Math.min(i + 1, TUTORIAL_STEPS.length - 1));
      }, 600);
      return () => clearTimeout(t);
    }
    return undefined;
  }, [open, step.id, workspaceCount]);

  const canAdvance = !step.requiresSubject || workspaceCount >= 1;

  const handleNext = useCallback(() => {
    if (stepIndex >= TUTORIAL_STEPS.length - 1) close(true);
    else setStepIndex((i) => i + 1);
  }, [stepIndex, close]);

  return (
    <TutorialContext.Provider value={{ startTutorial }}>
      {children}
      {open && (
        <TutorialOverlay
          step={step}
          stepIndex={stepIndex}
          stepCount={TUTORIAL_STEPS.length}
          canAdvance={canAdvance}
          onNext={handleNext}
          onBack={() => setStepIndex((i) => Math.max(i - 1, 0))}
          onSkip={() => close(true)}
        />
      )}
    </TutorialContext.Provider>
  );
}
