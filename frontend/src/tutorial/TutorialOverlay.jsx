import { useEffect, useRef, useState } from "react";
import "./tutorial.css";

// CSS-only spotlight tour card. The overlay itself never blocks
// pointer events, so the highlighted control stays usable
// (do-it-live); only the card captures clicks.
export default function TutorialOverlay({
  step,
  stepIndex,
  stepCount,
  canAdvance,
  onNext,
  onBack,
  onSkip,
  onLater,
}) {
  const [rect, setRect] = useState(null);
  const cardRef = useRef(null);
  const nextRef = useRef(null);
  const reduced = typeof window !== "undefined"
    && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  // Measure the target and keep measuring while open, so the
  // spotlight glides with layout changes, scrolling and resizes.
  useEffect(() => {
    let frame = 0;
    let last = null;
    const measure = () => {
      const el = step.target ? document.querySelector(step.target) : null;
      const r = el && el.getClientRects().length
        ? el.getBoundingClientRect()
        : null;
      const next = r && r.width > 0 && r.height > 0
        ? { top: r.top, left: r.left, width: r.width, height: r.height }
        : null;
      const changed = JSON.stringify(next) !== JSON.stringify(last);
      if (changed) {
        last = next;
        setRect(next);
      }
      frame = requestAnimationFrame(measure);
    };
    const el = step.target ? document.querySelector(step.target) : null;
    el?.scrollIntoView({
      block: "center",
      behavior: reduced ? "auto" : "smooth",
    });
    frame = requestAnimationFrame(measure);
    return () => cancelAnimationFrame(frame);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step.id]);

  // Focus the primary action when the step changes.
  useEffect(() => {
    (nextRef.current || cardRef.current)?.focus({ preventScroll: true });
  }, [step.id]);

  // Esc skips; Tab cycles within the card plus any focusable
  // controls inside the spotlighted element (do-it-live fields).
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onSkip();
        return;
      }
      if (e.key !== "Tab") return;
      const cardEls = cardRef.current
        ? [...cardRef.current.querySelectorAll("button:not([disabled])")]
        : [];
      const target = step.target ? document.querySelector(step.target) : null;
      const targetEls = target
        ? [...target.querySelectorAll(
          "input:not([disabled]), button:not([disabled]), select, textarea, a[href]",
        )].filter((el) => el.offsetParent !== null)
        : [];
      const cycle = [...targetEls, ...cardEls];
      if (!cycle.length) return;
      const idx = cycle.indexOf(document.activeElement);
      if (idx === -1) return;
      e.preventDefault();
      const nextIdx = e.shiftKey
        ? (idx - 1 + cycle.length) % cycle.length
        : (idx + 1) % cycle.length;
      cycle[nextIdx].focus();
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [step.id, step.target, onSkip]);

  const isLast = stepIndex === stepCount - 1;
  const pad = 8;
  const highlightStyle = rect
    ? {
      top: rect.top - pad,
      left: rect.left - pad,
      width: rect.width + pad * 2,
      height: rect.height + pad * 2,
    }
    : null;

  // Card sits below the target when there is room, above it
  // otherwise; without a target it centres. On narrow screens the
  // stylesheet turns it into a bottom sheet (inline position is
  // only applied on wider viewports).
  let cardStyle;
  if (rect && typeof window !== "undefined" && window.innerWidth >= 640) {
    const cardWidth = 340;
    const left = Math.min(
      Math.max(16, rect.left + rect.width / 2 - cardWidth / 2),
      window.innerWidth - cardWidth - 16,
    );
    const below = rect.top + rect.height + 20;
    cardStyle = below + 240 < window.innerHeight
      ? { top: below, left, width: cardWidth }
      : { bottom: window.innerHeight - rect.top + 20, left, width: cardWidth };
  }

  return (
    <div className="tutorial-layer">
      {highlightStyle && (
        <div className="tutorial-highlight" style={highlightStyle} aria-hidden="true" />
      )}
      <div
        ref={cardRef}
        className={`tutorial-card${rect ? "" : " tutorial-card-centred"}`}
        style={cardStyle}
        role="dialog"
        aria-modal="true"
        aria-labelledby="tutorial-title"
        tabIndex={-1}
      >
        <div aria-live="polite">
          <h2 id="tutorial-title">{step.title}</h2>
          <p>{step.body}</p>
        </div>
        <div className="tutorial-dots" aria-hidden="true">
          {Array.from({ length: stepCount }, (_, i) => (
            <span key={i} className={i === stepIndex ? "on" : ""} />
          ))}
        </div>
        <p className="tutorial-step-count">
          Step {stepIndex + 1} of {stepCount}
        </p>
        <div className="tutorial-actions">
          <button type="button" className="tutorial-skip" onClick={onSkip}>
            Skip tutorial
          </button>
          {stepIndex > 0 && (
            <button type="button" className="tutorial-back" onClick={onBack}>
              Back
            </button>
          )}
          {step.requiresSubject && !canAdvance && onLater && (
            <button type="button" className="tutorial-back" onClick={onLater}>
              I&rsquo;ll do this later
            </button>
          )}
          <button
            ref={nextRef}
            type="button"
            className="tutorial-next"
            onClick={onNext}
            disabled={!canAdvance}
          >
            {isLast ? "Finish" : "Next"}
          </button>
        </div>
        {step.requiresSubject && !canAdvance && (
          <p className="tutorial-hint">
            Create your subject above to continue, or choose
            &ldquo;I&rsquo;ll do this later&rdquo;.
          </p>
        )}
      </div>
    </div>
  );
}
