import assert from "node:assert/strict";
import test from "node:test";
import {
  COLD_START_ATTEMPT_TIMEOUT_MS, COLD_START_BUDGET_MS,
  COLD_START_DELAYS_MS, coldStartAttemptTimeoutMs, coldStartDelayMs,
  isRetryableLoadError, shouldAutoRetry,
} from "./coldStart.js";

test("only transient wake-up failures auto-retry", () => {
  for (const status of [0, 502, 503, 504]) {
    assert.equal(isRetryableLoadError({ status }), true, String(status));
  }
  for (const status of [400, 401, 403, 404, 422, 429, 500]) {
    assert.equal(isRetryableLoadError({ status }), false, String(status));
  }
  assert.equal(isRetryableLoadError(null), false);
  assert.equal(isRetryableLoadError(new Error("x")), false);
});

test("retry schedule is bounded and ends in a shown error", () => {
  assert.deepEqual(
    COLD_START_DELAYS_MS.map((_, i) => coldStartDelayMs(i + 1)),
    COLD_START_DELAYS_MS);
  assert.equal(coldStartDelayMs(COLD_START_DELAYS_MS.length + 1), null);
  assert.equal(coldStartDelayMs(0), null);
  assert.equal(shouldAutoRetry({ status: 503 }, 1), true);
  assert.equal(
    shouldAutoRetry({ status: 503 }, COLD_START_DELAYS_MS.length + 1),
    false);
  assert.equal(shouldAutoRetry({ status: 401 }, 1), false);
});

test("total cold-start wait is bounded by the budget", () => {
  // Simulate worst case: every attempt runs to its timeout.
  let elapsed = 0;
  for (let n = 0; ; n += 1) {
    const timeout = coldStartAttemptTimeoutMs(elapsed);
    assert.notEqual(timeout, null);
    assert.ok(timeout <= COLD_START_ATTEMPT_TIMEOUT_MS);
    elapsed += timeout;
    if (!shouldAutoRetry({ status: 0 }, n + 1, elapsed)) break;
    elapsed += coldStartDelayMs(n + 1);
  }
  assert.ok(elapsed <= COLD_START_BUDGET_MS, String(elapsed));
  assert.equal(coldStartAttemptTimeoutMs(COLD_START_BUDGET_MS), null);
  assert.equal(shouldAutoRetry({ status: 503 }, 1, COLD_START_BUDGET_MS), false);
});
