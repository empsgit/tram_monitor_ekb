import type { NextStop, VehicleData } from "./ws-client";

export type Coord = [number, number];

export interface VehicleView {
  position: Coord;
  trail: Coord[];
  stops: NextStop[];
  signalLost: boolean;
  projected: boolean;
  moving: boolean;
}

/** A short visual handover to a new path. Never changes the fix or the ETA clock. */
export interface Correction {
  start: number;
  duration: number;
  joinAge: number;
  offset: Coord;
  lead: number;
}

export function beginCorrection(
  prev: VehicleData, from: Coord, next: VehicleData, now: number,
): Correction | undefined {
  const at = Date.parse(next.timestamp ?? "");
  const gap = at - Date.parse(prev.timestamp ?? "");
  if (!(gap > 0 && gap <= 60_000) || prev.signal_lost || prev.direction_status !== "confirmed" ||
      prev.id !== next.id || prev.route_id !== next.route_id || prev.route !== next.route ||
      prev.direction !== next.direction || !next.forecast) return;
  const target = vehicleView(next, true, now);
  if (!target.projected) return;

  // Join the nearest point of the *elapsed* path, then follow its bends.
  // Replaying the whole path from GPS would pull a moving marker backwards.
  const lonScale = Math.cos(next.lat * Math.PI / 180);
  let distance = Infinity;
  let joinAge = 0;
  let offset: Coord = [0, 0];
  for (let i = 1; i < target.trail.length; i++) {
    const [lat, lon] = target.trail[i - 1];
    const dy = target.trail[i][0] - lat;
    const dx = (target.trail[i][1] - lon) * lonScale;
    const y = from[0] - lat;
    const x = (from[1] - lon) * lonScale;
    const lengthSq = dx * dx + dy * dy;
    const f = lengthSq ? Math.max(0, Math.min(1, (x * dx + y * dy) / lengthSq)) : 0;
    const metres = Math.hypot(y - f * dy, x - f * dx) * 111320;
    if (metres >= distance) continue;
    distance = metres;
    const start = next.forecast.path[i - 1][0];
    const end = Math.min(next.forecast.path[i][0], (now - at) / 1000);
    joinAge = start + f * (end - start);
    offset = [y - f * dy, (x - f * dx) / lonScale];
  }
  // Never draw a long shortcut across town to reconcile a discontinuity.
  if (distance > 120) return;
  const [lat, lon] = target.position;
  const delta = Math.hypot(from[0] - lat, (from[1] - lon) * lonScale) * 111320;
  if (delta < 0.5) return;
  return {
    start: now, duration: Math.min(3000, 500 + delta * 25),
    joinAge, offset, lead: distance / Math.max(2, next.speed / 3.6),
  };
}

/** Project from ATIME, never from the previous frame or WebSocket delivery time. */
export function vehicleView(
  v: VehicleData, enabled: boolean, now = Date.now(), correction?: Correction,
): VehicleView {
  const age = v.timestamp ? (now - Date.parse(v.timestamp)) / 1000 : NaN;
  const signalLost = v.signal_lost || !Number.isFinite(age) || age > 120;
  const gps: Coord = [v.lat, v.lon];
  const actual: VehicleView = {
    position: gps, stops: v.next_stops, trail: [], signalLost, projected: false, moving: false,
  };
  const forecast = v.forecast;
  if (!enabled || signalLost || age < 0 || !forecast || !Number.isFinite(forecast.valid_for_seconds) ||
      age > Math.min(60, forecast.valid_for_seconds) ||
      v.speed <= 0 || v.direction == null || v.direction_status !== "confirmed" ||
      forecast.path.length < 2) return actual;

  const [start, lat, lon] = forecast.path[0];
  const last = forecast.path[forecast.path.length - 1][0];
  if (start !== 0 || lat !== v.lat || lon !== v.lon || last > forecast.valid_for_seconds) return actual;
  let cursor = Math.min(age, last);
  let residual = 0;
  const correcting = correction && now < correction.start + correction.duration;
  if (correcting) {
    // Ease to the join, then advance along the path's own time scale. The
    // destination advances with ATIME even while we reconcile the two fixes.
    const t = Math.max(0, (now - correction.start) / correction.duration);
    const fraction = t * t * (3 - 2 * t);
    const join = Math.min(correction.joinAge, cursor);
    const remaining = (cursor - join + correction.lead) * fraction - correction.lead;
    cursor = join + Math.max(0, remaining);
    if (remaining < 0) residual = -remaining / correction.lead;
  }

  const trail = [gps];
  let elapsed = 0;
  for (let i = 1; i < forecast.path.length; i++) {
    const [seconds, lat, lon] = forecast.path[i];
    if (!Number.isFinite(seconds) || !Number.isFinite(lat) || !Number.isFinite(lon) || seconds <= elapsed) {
      return actual;
    }
    if (i === 1 || elapsed < cursor) {
      const [prevLat, prevLon] = trail[trail.length - 1];
      const t = Math.min(1, (cursor - elapsed) / (seconds - elapsed));
      trail.push([prevLat + (lat - prevLat) * t, prevLon + (lon - prevLon) * t]);
    }
    elapsed = seconds;
  }
  const position = trail[trail.length - 1];
  if (correction && residual) {
    position[0] += correction.offset[0] * residual;
    position[1] += correction.offset[1] * residual;
  }
  return {
    position, trail, stops: forecast.next_stops, signalLost, projected: true,
    moving: age < last || !!correcting,
  };
}
