import type { NextStop, VehicleData } from "./ws-client";

type Coord = [number, number];

export interface VehicleView {
  position: Coord;
  trail: Coord[];
  stops: NextStop[];
  signalLost: boolean;
  projected: boolean;
}

/** Project from ATIME, never from the previous frame or WebSocket delivery time. */
export function vehicleView(v: VehicleData, enabled: boolean, now = Date.now()): VehicleView {
  const age = v.timestamp ? (now - Date.parse(v.timestamp)) / 1000 : NaN;
  const signalLost = v.signal_lost || !Number.isFinite(age) || age > 120;
  const gps: Coord = [v.lat, v.lon];
  const actual: VehicleView = {
    position: gps, stops: v.next_stops, trail: [], signalLost, projected: false,
  };
  const forecast = v.forecast;
  if (!enabled || signalLost || age < 0 || !forecast || age > forecast.valid_for_seconds ||
      v.speed <= 0 || v.direction == null || v.direction_status !== "confirmed" ||
      forecast.path.length < 2) return actual;

  const trail = [gps];
  let elapsed = 0;
  for (const [seconds, lat, lon] of forecast.path.slice(1)) {
    if (![seconds, lat, lon].every(Number.isFinite) || seconds <= elapsed) return actual;
    const [prevLat, prevLon] = trail[trail.length - 1];
    const t = Math.min(1, (age - elapsed) / (seconds - elapsed));
    trail.push([prevLat + (lat - prevLat) * t, prevLon + (lon - prevLon) * t]);
    if (age <= seconds) break;
    elapsed = seconds;
  }
  return {
    position: trail[trail.length - 1], trail, stops: forecast.next_stops, signalLost, projected: true,
  };
}
