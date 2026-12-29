import { useEffect, useRef, useState } from "react";
import "./tutorial.css";

function findTarget(step) {
  if (!step.target) return null;
  // First match that is actually rendered (hidden panes and
  // unmounted forms measure 0x0 and are skipped).
  for (const el of document.querySelectorAll(step.target)) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) return el;
  }
  return null;
}

// CSS-only spotlight tour card. The overlay never blocks pointer
// events, so the highlighted control stays usable (do-it-live);
// only the card captures clicks. Step 1 is modal; later steps are
// non-modal coachmarks so typing in the spotlight is never
// trapped. The spotlight rect snaps (no animated geometry —
// repaint jank on mobile); only the card fades.
export default function TutorialOverlay({
  step,
  stepIndex,
  stepCount,
  canAdvance,
  onNext,
  onBack,
  onSkip,
}) {
  const [rect, setRect] = useState(null);
  const [cardHeight, setCardHeight] = useState(260);
  const cardRef = useRef(null);
  const nextRef = useRef(null);
  const reduced = typeof window !== "undefined"
    && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  const modal = stepIndex === 0;

  // Measure after the app has prepared the step's surface: tab
  // switches unhide panes, so wait two frames before the first
  // measure, then follow capture-phase scroll (nested scroll
  // containers), resize and target size changes.
  useEffect(() => {
    let raf1 = 0;
    let raf2 = 0;
    let settleTimer = 0;
    let observer = null;
    const measure = () => {
      const el = findTarget(step);
      if (!el) {
        setRect(null);
        return;
      }
      const r = el.getBoundingClientRect();
      setRect({ top: r.top, left: r.left, width: r.width, height: r.height });
      if (observer && observer._el !== el) {
        observer.disconnect();
        observer.observe(el);
        // Keep watching the body too: layout shifts elsewhere
        // (subject chips appearing) move the target.
        observer.observe(document.body);
        observer._el = el;
      }
    };
    raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => {
        const el = findTarget(step);
        el?.scrollIntoView({
          block: "center",
          behavior: reduced ? "auto" : "smooth",
        });
        measure();
        // Scrolling settles after the smooth scroll; remeasure.
        settleTimer = setTimeout(measure, reduced ? 0 : 350);
      });
    });
    observer = typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(measure)
      : null;
    if (observer) observer.observe(document.body);
    window.addEventListener("scroll", measure, true);
    window.addEventListener("resize", measure);
    return () => {
      cancelAnimationFrame(raf1);
      cancelAnimationFrame(raf2);
      clearTimeout(settleTimer);
      observer?.disconnect();
      window.removeEventListener("scroll", measure, true);
      window.removeEventListener("resize", measure);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step.id]);

  // Track the card's real height so desktop placement can clamp
  // it fully inside the viewport on short laptop screens.
  useEffect(() => {
    const h = cardRef.current?.offsetHeight;
    if (h && Math.abs(h - cardHeight) > 1) setCardHeight(h);
  });

  // Focus: modal step focuses Next; the create step focuses the
  // real name field when present so the user can just type.
  useEffect(() => {
    if (step.id === "create-subject") {
      const input = findTarget(step)?.querySelector?.("input");
      if (input) {
        input.focus({ preventScroll: true });
        return;
      }
    }
    (nextRef.current || cardRef.current)?.focus({ preventScroll: true });
  }, [step.id, step.target]);

  // Esc dismisses (same as Skip). Focus is trapped only on the
  // modal first step; coachmark steps never block typing.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onSkip();
        return;
      }
      if (!modal || e.key !== "Tab") return;
      const cycle = cardRef.current
        ? [...cardRef.current.querySelectorAll("button:not([disabled])")]
        : [];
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
  }, [modal, onSkip]);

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
  // >= 600 matches the rail breakpoint in styles.css; below it
  // the stylesheet's bottom sheet takes over.
  if (rect && typeof window !== "undefined" && window.innerWidth >= 600) {
    const cardWidth = 340;
    const left = Math.min(
      Math.max(16, rect.left + rect.width / 2 - cardWidth / 2),
      window.innerWidth - cardWidth - 16,
    );
    const below = rect.top + rect.height + 20;
    const desiredTop = below + cardHeight <= window.innerHeight - 16
      ? below
      : rect.top - 20 - cardHeight;
    // Clamp inside the viewport: when neither below nor above
    // fits (~700px-tall laptops) the card overlaps the target
    // edge instead of clipping off-screen; CSS caps its height
    // and scrolls internally as a last resort.
    const top = Math.min(
      Math.max(16, desiredTop),
      Math.max(16, window.innerHeight - cardHeight - 16),
    );
    cardStyle = { top, left, width: cardWidth };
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
        aria-modal={modal}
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
            Skip tour
          </button>
          {stepIndex > 0 && (
            <button type="button" className="tutorial-back" onClick={onBack}>
              Back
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
            Create your subject above and the tour continues on its
            own — or Skip tour to do it later.
          </p>
        )}
      </div>
    </div>
  );
}
