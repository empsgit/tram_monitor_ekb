import test from "node:test";
import assert from "node:assert/strict";
import { beginCorrection, vehicleView } from "../src/services/forecast.ts";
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
    { forecast: { ...tram.forecast, path: [[0, 56, 61], [12, 56.801, 60.6]] } },
    { forecast: { ...tram.forecast, path: [[0, tram.lat, tram.lon], [5, NaN, 60.6]] } },
    { forecast: { ...tram.forecast, path: [...tram.forecast.path, [5, 56.801, 60.603]] } },
  ]) {
    const view = vehicleView({ ...tram, ...override }, true, now + 10_000);
    assert.equal(view.projected, false);
    assert.deepEqual(view.position, [tram.lat, tram.lon]);
    assert.deepEqual(view.trail, []);
  }
});

const previous = { ...tram, timestamp: new Date(now - 15_000).toISOString() };

test("frame positions follow the timed path and stop at its end even with time left", () => {
  const start = vehicleView(tram, true, now + 5_000);
  const frame = vehicleView(tram, true, now + 5_016);
  assert.ok(frame.moving && frame.position[0] > start.position[0]);
  assert.ok(Math.abs(frame.position[0] - 56.8005016) < 1e-10);
  assert.equal(frame.position[1], tram.lon);
  const last = vehicleView(tram, true, now + 30_000);
  assert.ok(last.projected && !last.moving);
  assert.deepEqual(vehicleView(tram, true, now + 59_000).position, last.position);
  assert.ok(!vehicleView(tram, true, now + 61_000).projected);
});

test("a new forecast joins at the displayed position and rounds the bend without cutting across", () => {
  const received = now + 20_000;
  const from = [56.8005, 60.6];
  const original = structuredClone(tram);
  const transition = beginCorrection(previous, from, tram, received);
  assert.ok(transition);
  const frame = ms => vehicleView(tram, true, received + ms, transition);
  assert.deepEqual(frame(0).position, from);
  let prev = from;
  for (let ms = 0; ms < transition.duration; ms += 16) {
    const view = frame(ms);
    const [lat, lon] = view.position;
    assert.ok(lat >= prev[0] && lon >= prev[1]);
    assert.ok(lat === 56.801 || lon === 60.6);
    assert.deepEqual(view.trail[0], [tram.lat, tram.lon]);
    assert.equal(view.stops, tram.forecast.next_stops);
    prev = view.position;
  }
  assert.deepEqual(frame(transition.duration), vehicleView(tram, true, received + transition.duration));
  assert.deepEqual(tram, original);
});

test("a small GPS offset converges even when the new path already ended", () => {
  const received = now + 40_000;
  const from = [56.8011, 60.601];
  const transition = beginCorrection(previous, from, tram, received);
  assert.ok(transition);
  const first = vehicleView(tram, true, received, transition);
  assert.deepEqual(first.position, from);
  assert.ok(first.moving);
  const last = vehicleView(tram, true, received + 3001, transition);
  assert.ok(!last.moving);
  assert.deepEqual(last.position, [56.801, 60.602]);
});

test("invalid or duplicate fixes never start a handover and a correction cannot extend a forecast", () => {
  const received = now + 59_900;
  const from = [56.801, 60.601];
  for (const before of [
    tram, { ...previous, id: "another" }, { ...previous, route_id: 9 },
    { ...previous, direction: 1 }, { ...previous, direction_status: "learning" },
    { ...previous, signal_lost: true }, { ...previous, timestamp: new Date(now - 61_000).toISOString() },
    { ...previous, timestamp: new Date(now + 1000).toISOString() },
  ]) assert.equal(beginCorrection(before, from, tram, received), undefined);
  assert.equal(beginCorrection(previous, [56.81, 60.61], tram, received), undefined);
  const transition = beginCorrection(previous, from, tram, received);
  assert.ok(transition);
  for (const override of [{ speed: 0 }, { signal_lost: true }, { forecast: null }, { direction: null }]) {
    const v = { ...tram, ...override };
    assert.equal(beginCorrection(previous, from, v, received), undefined);
    assert.deepEqual(vehicleView(v, true, received, transition).position, [tram.lat, tram.lon]);
  }
  assert.deepEqual(vehicleView(tram, false, received, transition).position, [tram.lat, tram.lon]);
  assert.deepEqual(vehicleView(tram, true, received + 101, transition).position, [tram.lat, tram.lon]);
});
