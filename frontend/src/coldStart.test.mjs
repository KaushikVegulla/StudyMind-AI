import assert from "node:assert/strict";
import test from "node:test";
import {
  COLD_START_DELAYS_MS, coldStartDelayMs, isRetryableLoadError,
  shouldAutoRetry,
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
