import test from "node:test";
import assert from "node:assert/strict";
import { arrivalExpiresAt, getStopArrivals } from "../src/services/api-client.ts";

test("forecast is opt-in and keeps the route filter and cancellation signal", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async () => Response.json({ arrivals: [] }));
  const controller = new AbortController();
  await getStopArrivals(3);
  await getStopArrivals(3, 5);
  await getStopArrivals(3, undefined, undefined, true);
  await getStopArrivals(3, 5, controller.signal, true);
  assert.deepEqual(request.mock.calls.map((call) => call.arguments[0]), [
    "/api/stops/3/arrivals",
    "/api/stops/3/arrivals?route=5",
    "/api/stops/3/arrivals?forecast=true",
    "/api/stops/3/arrivals?route=5&forecast=true",
  ]);
  controller.abort();
  assert.equal(request.mock.calls.at(-1).arguments[1].signal.aborted, true);
});

test("a cache hit or repeated response cannot refresh an old GPS timestamp", () => {
  const fix = { timestamp: "2026-01-01T10:00:00Z", signal_lost: false };
  const at = Date.parse(fix.timestamp);
  assert.equal(arrivalExpiresAt(fix, at + 10_000), at + 120_000);
  assert.equal(arrivalExpiresAt(fix, at + 130_000), at + 120_000);
  assert.equal(arrivalExpiresAt({ ...fix, signal_lost: true }, at), 0);
  assert.equal(arrivalExpiresAt({ ...fix, timestamp: null }, at), 0);
  assert.equal(arrivalExpiresAt({ ...fix, timestamp: "invalid" }, at), 0);
});
