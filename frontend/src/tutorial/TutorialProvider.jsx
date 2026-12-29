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
  TUTORIAL_COMPLETED_KEY,
  TUTORIAL_PROMPTED_KEY,
  TUTORIAL_STEPS,
  readFlag,
  shouldAutoShow,
  shouldSoftPrompt,
  writeFlag,
} from "./steps";

const TutorialContext = createContext({ startTutorial: () => {} });

export function useTutorial() {
  return useContext(TutorialContext);
}

// Replay control for the account popover / header.
export function TutorialReplayButton({ onStart }) {
  const { startTutorial } = useTutorial();
  return (
    <button
      type="button"
      className="text-link tutorial-replay"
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
// subjects; a soft prompt at most once for users who already have
// subjects; never for anonymous visitors. Completion is a
// localStorage flag for v1 — sign-out does not clear it, and
// signing out mid-tour closes the tour without completing it.
export default function TutorialProvider({
  signedIn,
  workspaceCount,
  wsLoaded,
  onPrepareStep,
  children,
}) {
  const [open, setOpen] = useState(false);
  const [stepIndex, setStepIndex] = useState(0);
  const [softPrompt, setSoftPrompt] = useState(false);
  const [completed, setCompleted] = useState(() =>
    readFlag(window.localStorage, TUTORIAL_COMPLETED_KEY));
  const startedWithZeroRef = useRef(false);
  const returnFocusRef = useRef(null);
  const autoShownRef = useRef(false);

  const step = TUTORIAL_STEPS[stepIndex];

  const startTutorial = useCallback(() => {
    returnFocusRef.current = document.activeElement;
    startedWithZeroRef.current = workspaceCount === 0;
    setSoftPrompt(false);
    setStepIndex(0);
    setOpen(true);
  }, [workspaceCount]);

  const close = useCallback((markCompleted) => {
    if (markCompleted) {
      writeFlag(window.localStorage, TUTORIAL_COMPLETED_KEY);
      setCompleted(true);
    }
    setOpen(false);
    returnFocusRef.current?.focus?.({ preventScroll: true });
  }, []);

  // Auto-show / soft-prompt decisions once subjects have loaded.
  useEffect(() => {
    if (open || autoShownRef.current) return;
    const state = { signedIn, workspaceCount, wsLoaded, completed };
    if (shouldAutoShow(state)) {
      autoShownRef.current = true;
      startTutorial();
    } else if (shouldSoftPrompt({
      ...state,
      prompted: readFlag(window.localStorage, TUTORIAL_PROMPTED_KEY),
    })) {
      setSoftPrompt(true);
    }
  }, [signedIn, workspaceCount, wsLoaded, completed, open, startTutorial]);

  // Sign-out mid-tour: unmount without writing completion.
  useEffect(() => {
    if (!signedIn) {
      setOpen(false);
      setSoftPrompt(false);
    }
  }, [signedIn]);

  // Let the app prepare the surface a step spotlights (switch tab,
  // open the add-subject form) before measuring.
  useEffect(() => {
    if (open) onPrepareStep?.(step.id);
  }, [open, step.id, onPrepareStep]);

  // Do-it-live: creating the first subject during the create step
  // advances the tour on its own.
  useEffect(() => {
    if (
      open
      && step.id === "create-subject"
      && startedWithZeroRef.current
      && workspaceCount >= 1
    ) {
      const t = setTimeout(
        () => setStepIndex((i) => Math.min(i + 1, TUTORIAL_STEPS.length - 1)),
        600,
      );
      return () => clearTimeout(t);
    }
    return undefined;
  }, [open, step.id, workspaceCount]);

  const canAdvance = !step.requiresSubject || workspaceCount >= 1;

  const handleNext = useCallback(() => {
    if (stepIndex >= TUTORIAL_STEPS.length - 1) close(true);
    else setStepIndex((i) => i + 1);
  }, [stepIndex, close]);

  const dismissSoftPrompt = useCallback(() => {
    writeFlag(window.localStorage, TUTORIAL_PROMPTED_KEY);
    setSoftPrompt(false);
  }, []);

  return (
    <TutorialContext.Provider value={{ startTutorial }}>
      {children}
      {softPrompt && !open && (
        <div className="tutorial-soft-prompt" role="status">
          <span>New here? Take the short tour.</span>
          <button
            type="button"
            onClick={() => {
              writeFlag(window.localStorage, TUTORIAL_PROMPTED_KEY);
              startTutorial();
            }}
          >
            Start tutorial
          </button>
          <button
            type="button"
            className="tutorial-skip"
            onClick={dismissSoftPrompt}
          >
            Not now
          </button>
        </div>
      )}
      {open && (
        <TutorialOverlay
          step={step}
          stepIndex={stepIndex}
          stepCount={TUTORIAL_STEPS.length}
          canAdvance={canAdvance}
          onNext={handleNext}
          onBack={() => setStepIndex((i) => Math.max(i - 1, 0))}
          onSkip={() => close(true)}
          onLater={() => setStepIndex((i) => i + 1)}
        />
      )}
    </TutorialContext.Provider>
  );
}
