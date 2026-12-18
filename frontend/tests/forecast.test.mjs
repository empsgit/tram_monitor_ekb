import test from "node:test";
import assert from "node:assert/strict";
import { vehicleView } from "../src/services/forecast.ts";
import { Store } from "../src/services/state.ts";

const now = Date.parse("2026-12-18T12:00:00Z");
const tram = {
  id: "v", lat: 56.8, lon: 60.6, speed: 20, route: "3",
  timestamp: new Date(now).toISOString(), signal_lost: false,
  direction: 0, direction_status: "confirmed",
  next_stops: [{ id: 2, eta_seconds: 76 }],
  forecast: {
    valid_for_seconds: 60,
    path: [[0, 56.8, 60.6], [10, 56.801, 60.6], [30, 56.801, 60.602]],
    next_stops: [{ id: 2, eta_seconds: 48 }],
  },
};

test("forecast is off initially and switching never modifies the fix or double-counts its age", () => {
  const store = new Store();
  store.updateVehicles([tram]);
  const changes = [];
  store.subscribe(change => changes.push(change));
  const display = () => vehicleView(store.state.vehicles.get("v"), store.state.forecastEnabled, now + 20_000);
  const gps = display();
  assert.equal(gps.projected, false);
  assert.deepEqual(gps.position, [56.8, 60.6]);
  assert.equal(gps.stops[0].eta_seconds, 76);
  store.setForecastEnabled(true);
  assert.equal(display().projected, true);
  assert.equal(display().stops[0].eta_seconds, 48);
  assert.equal(display().position[0], 56.801);
  assert.ok(Math.abs(display().position[1] - 60.601) < 1e-8);
  assert.deepEqual(display().trail.slice(0, 2), [[56.8, 60.6], [56.801, 60.6]]);
  store.setForecastEnabled(false);
  assert.deepEqual(display(), gps);
  assert.deepEqual(changes, ["forecast", "forecast"]);
});

test("an identical packet cannot restart projection, a new observation resets it", () => {
  assert.deepEqual(vehicleView(tram, true, now + 45_000).position, [56.801, 60.602]);
  const expired = vehicleView({ ...tram }, true, now + 61_000);
  assert.equal(expired.projected, false);
  assert.deepEqual(expired.position, [tram.lat, tram.lon]);
  assert.equal(vehicleView(tram, true, now + 121_000).signalLost, true);
  const stopped = { ...tram, timestamp: new Date(now + 20_000).toISOString(), lat: 56.8005, speed: 0 };
  assert.deepEqual(vehicleView(stopped, true, now + 25_000).position, [56.8005, 60.6]);
});

test("unreliable or unavailable forecasts always fall back to actual coordinates", () => {
  for (const override of [
    { forecast: null }, { speed: 0 }, { signal_lost: true }, { direction: null },
    { direction_status: "learning" }, { timestamp: "invalid" }, { timestamp: null },
    { timestamp: new Date(now + 25_000).toISOString() },
    { forecast: { ...tram.forecast, path: [[0, 56, 61], [0, NaN, 61]] } },
  ]) {
    const view = vehicleView({ ...tram, ...override }, true, now + 10_000);
    assert.equal(view.projected, false);
    assert.deepEqual(view.position, [tram.lat, tram.lon]);
    assert.deepEqual(view.trail, []);
  }
});
