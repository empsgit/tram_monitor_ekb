/** REST API client for routes, stops, etc. */

export interface RouteInfo {
  id: number;
  number: string;
  name: string;
  color: string;
  geometry: number[][] | null;
  stop_ids: number[];
}

export interface StopInfo {
  id: number;
  name: string;
  direction: string;
  lat: number;
  lon: number;
}

export interface StopArrival {
  vehicle_id: string;
  board_num: string;
  route: string;
  route_id: number | null;
  eta_seconds: number | null;
  eta_min_seconds?: number | null;
  eta_max_seconds?: number | null;
  eta_source?: "history" | "mixed" | "fallback";
  signal_lost: boolean;
  gps_adjusted: boolean;
  timestamp: string | null;
}

export interface StopArrivals {
  stop_id: number;
  stop_name: string;
  arrivals: StopArrival[];
}

// Match JourneyTracker.FRESH_SECONDS. A repeated response cannot renew a GPS fix.
export function arrivalExpiresAt(arrival: StopArrival, receivedAt: number): number {
  if (arrival.signal_lost) return 0;
  const observedAt = arrival.timestamp ? Date.parse(arrival.timestamp) : NaN;
  return Number.isFinite(observedAt) ? Math.min(observedAt, receivedAt) + 120_000 : 0;
}

const BASE = "/api";

async function fetchJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const timeout = AbortSignal.timeout(10000);
  const resp = await fetch(`${BASE}${path}`, { signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
  if (!resp.ok) throw new Error(`API error ${resp.status}: ${path}`);
  return resp.json();
}

export async function getRoutes(): Promise<RouteInfo[]> {
  return fetchJson("/routes");
}

export async function getStops(): Promise<StopInfo[]> {
  return fetchJson("/stops");
}

export async function getStopArrivals(
  stopId: number,
  route?: number,
  signal?: AbortSignal,
  forecast = false
): Promise<StopArrivals> {
  const params = new URLSearchParams();
  if (route != null) params.set("route", String(route));
  if (forecast) params.set("forecast", "true");
  return fetchJson(`/stops/${stopId}/arrivals${params.size ? `?${params}` : ""}`, signal);
}
