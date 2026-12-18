/** Renders station arrivals detail. */

import { arrivalExpiresAt, getStopArrivals, type StopInfo, type StopArrival, type StopArrivals } from "../services/api-client";
import { LatestRequest } from "../services/latest-request";
import { store } from "../services/state";
import { flyTo } from "../map/map-controller";
import { escapeHtml } from "./escape-html";

function formatEta(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  if (seconds < 60) return "<1 мин";
  return `${Math.ceil(seconds / 60)} мин`;
}

function arrivalSource(arrival: StopArrival, forecast: boolean): string {
  const adjusted = forecast && arrival.gps_adjusted;
  switch (arrival.eta_source) {
    case "history": return adjusted ? "GPS + история" : "По истории";
    case "mixed": return adjusted ? "GPS + история и оценка" : "Частично по истории";
    default: return adjusted ? "GPS + оценка" : "Оценка, мало истории";
  }
}

function stopDisplayName(stop: StopInfo): string {
  return stop.direction ? `${stop.name} (${stop.direction})` : stop.name;
}

function stationHeader(stop: StopInfo): string {
  return `
    <div class="station-header-row">
      <div class="station-name">${escapeHtml(stopDisplayName(stop))}</div>
      <button class="station-clear-btn" type="button" data-action="clear-stop">Сбросить</button>
    </div>
  `;
}

function bindClearSelection(container: HTMLElement): void {
  const clearBtn = container.querySelector<HTMLButtonElement>('[data-action="clear-stop"]');
  if (!clearBtn) return;
  clearBtn.addEventListener("click", () => {
    store.selectStop(null);
  });
}

export function renderStopSearch(
  searchInput: HTMLInputElement,
  container: HTMLElement
): void {
  searchInput.addEventListener("input", () => {
    store.selectStop(null);
    cancelStationDetail();
    const q = searchInput.value.toLowerCase().trim();
    if (q.length < 2) {
      container.innerHTML = "";
      return;
    }

    const matches = store.state.stops.filter((s) =>
      s.name.toLowerCase().includes(q) ||
      (s.direction && s.direction.toLowerCase().includes(q))
    );

    container.innerHTML = "";
    for (const stop of matches.slice(0, 15)) {
      const displayName = stopDisplayName(stop);
      const el = document.createElement("div");
      el.className = "stop-result";
      el.textContent = displayName;
      el.addEventListener("click", () => {
        store.selectStop(stop.id);
        searchInput.value = displayName;
        flyTo(stop.lat, stop.lon, 16);
      });
      container.appendChild(el);
    }
  });
}

const requests = new LatestRequest();
type CachedArrivals = { data: StopArrivals; receivedAt: number };
const cache = new Map<string, CachedArrivals>();
let pendingKey: string | null = null;
let displayedKey: string | null = null;
let expiryTimer: number | undefined;

export function cancelStationDetail(): void {
  requests.cancel();
  window.clearTimeout(expiryTimer);
  pendingKey = null;
  displayedKey = null;
}

// Expire individual rows even if the next refresh is delayed or fails.
function expireArrivals(container: HTMLElement): void {
  window.clearTimeout(expiryTimer);
  const now = Date.now();
  let next = Infinity;
  for (const el of container.querySelectorAll<HTMLElement>("[data-expires]")) {
    const expires = Number(el.dataset.expires);
    if (expires > now) {
      next = Math.min(next, expires);
    } else {
      el.textContent = "Нет сигнала";
      el.removeAttribute("title");
      delete el.dataset.expires;
    }
  }
  if (next < Infinity) expiryTimer = window.setTimeout(() => expireArrivals(container), next - now);
}

function paint(container: HTMLElement, stop: StopInfo, { data, receivedAt }: CachedArrivals): void {
  store.setHighlightedVehicles(data.arrivals.map((a) => a.vehicle_id));
  let html = stationHeader(stop);
  if (!data.arrivals.length) {
    html += '<div style="color:var(--text-muted);padding:12px">Нет ближайших трамваев</div>';
  }
  for (const a of data.arrivals) {
    const source = arrivalSource(a, store.state.forecastEnabled);
    const range = a.eta_min_seconds != null && a.eta_max_seconds != null
      ? `, ${Math.floor(a.eta_min_seconds / 60)}-${Math.ceil(a.eta_max_seconds / 60)} мин` : "";
    html += `<div class="arrival-row">
      <div><span class="arrival-route" style="color:var(--accent)">${escapeHtml(a.route)}</span>
      <span style="color:var(--text-muted);font-size:12px;margin-left:6px">#${escapeHtml(a.board_num)}</span></div>
      <div class="arrival-eta" data-expires="${arrivalExpiresAt(a, receivedAt)}" title="${source}${range}">${formatEta(a.eta_seconds)}
      <div style="font-size:10px;color:var(--text-muted)">${source}</div></div>
    </div>`;
  }
  container.innerHTML = html;
  expireArrivals(container);
  bindClearSelection(container);
}

export async function renderStationDetail(container: HTMLElement, stop: StopInfo, refresh = false): Promise<void> {
  const forecast = store.state.forecastEnabled;
  const key = `${stop.id}:${forecast}`;
  if (store.state.selectedStop !== stop.id || pendingKey === key) return;
  const cached = cache.get(key);
  if (displayedKey !== key) {
    displayedKey = key;
    if (cached) paint(container, stop, cached);
    else {
      container.innerHTML = `${stationHeader(stop)}<div style="color:var(--text-muted);padding:12px">Загрузка...</div>`;
      bindClearSelection(container);
    }
  }
  if (!refresh && cached && Date.now() - cached.receivedAt < 10000) return;
  const request = requests.start();
  const isCurrent = () => request.isCurrent() && store.state.selectedStop === stop.id &&
    store.state.forecastEnabled === forecast;
  pendingKey = key;
  try {
    const data = await getStopArrivals(stop.id, undefined, request.signal, forecast);
    if (!isCurrent()) return;
    const entry = { data, receivedAt: Date.now() };
    cache.delete(key);
    cache.set(key, entry);
    if (cache.size > 100) cache.delete(cache.keys().next().value!);
    paint(container, stop, entry);
  } catch {
    if (!isCurrent()) return;
    if (cached) paint(container, stop, cached);
    else {
      store.setHighlightedVehicles(null);
      container.innerHTML = stationHeader(stop);
      bindClearSelection(container);
    }
    container.insertAdjacentHTML("beforeend", '<div style="color:var(--accent);padding:12px">Не удалось обновить данные. Повторим запрос.</div>');
  } finally {
    if (request.isCurrent()) pendingKey = null;
  }
}

export function setupStationAutoRefresh(container: HTMLElement): void {
  setInterval(() => {
    if (document.hidden) return;
    const stop = store.state.stops.find((s) => s.id === store.state.selectedStop);
    if (stop) void renderStationDetail(container, stop, true);
  }, 15000);
}
