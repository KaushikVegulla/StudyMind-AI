// Pure cold-start retry policy for the first workspace load.
// The free-tier backend can take ~a minute to wake; a transient
// failure there must retry on its own instead of stranding the
// user on a manual Try again. Auth/validation errors are final.

export const COLD_START_DELAYS_MS = [2_000, 4_000];
// Hard wall-clock bound for the whole bootstrap: per-attempt
// timeouts are capped at 30s and shrink to the remaining budget,
// so auto-retry can never strand the user for several minutes.
// After the budget, the error shows with a manual Retry.
export const COLD_START_BUDGET_MS = 90_000;
export const COLD_START_ATTEMPT_TIMEOUT_MS = 30_000;

export function coldStartAttemptTimeoutMs(elapsedMs) {
  const remaining = COLD_START_BUDGET_MS - Math.max(0, elapsedMs || 0);
  if (remaining <= 0) return null;
  return Math.min(COLD_START_ATTEMPT_TIMEOUT_MS, remaining);
}

export function isRetryableLoadError(err) {
  const status = err?.status;
  // 0 = no response (network/timeout); 502/503/504 = proxy or
  // backend still waking. Everything else (401/403/404/422…)
  // will not fix itself by waiting.
  return status === 0 || status === 502 || status === 503 || status === 504;
}

// Delay before retry number `attempt` (1-based), or null when
// the schedule is exhausted and the error should be shown.
export function coldStartDelayMs(attempt) {
  if (!Number.isInteger(attempt) || attempt < 1) return null;
  return attempt <= COLD_START_DELAYS_MS.length
    ? COLD_START_DELAYS_MS[attempt - 1] : null;
}

export function shouldAutoRetry(err, attempt, elapsedMs = 0) {
  const delay = coldStartDelayMs(attempt);
  if (!isRetryableLoadError(err) || delay === null) return false;
  // Only retry if a meaningful attempt still fits in the budget.
  return coldStartAttemptTimeoutMs(elapsedMs + delay) !== null
    && elapsedMs + delay < COLD_START_BUDGET_MS;
}
