/** Renders the vehicle list in the side panel. */

import type { VehicleData } from "../services/ws-client";
import { flyTo } from "../map/map-controller";
import { routeColor } from "../map/vehicle-layer";
import { vehicleView } from "../services/forecast";
import { store } from "../services/state";
import { escapeHtml } from "./escape-html";

function formatEta(seconds: number | null | undefined): string {
  if (seconds == null) return "";
  if (seconds < 60) return "<1 мин";
  return `${Math.ceil(seconds / 60)} мин`;
}

export function renderVehicleList(
  container: HTMLElement,
  vehicles: VehicleData[]
): void {
  const sorted = [...vehicles].sort((a, b) =>
    a.route.localeCompare(b.route, undefined, { numeric: true })
  );

  container.innerHTML = sorted.length === 0
    ? '<div style="color:var(--text-muted);text-align:center;padding:40px">Нет активных трамваев</div>'
    : "";

  for (const v of sorted) {
    const view = vehicleView(v, store.state.forecastEnabled);
    const card = document.createElement("div");
    card.className = "vehicle-card";
    card.addEventListener("click", () => flyTo(...vehicleView(v, store.state.forecastEnabled).position));

    const stopsHtml = view.stops.slice(0, 3).map((ns, i) => {
      const eta = view.signalLost ? "" : formatEta(ns.eta_seconds);
      const cls = i === 0 ? "next-stop" : "next-stop-dim";
      return `<div class="stop-row">
        <span class="${cls}">${escapeHtml(ns.name)}</span>
        ${eta ? `<span class="eta-badge">${eta}</span>` : ""}
      </div>`;
    }).join("");

    const signalTag = view.signalLost
      ? `<span style="color:#dc2626;font-size:11px;font-weight:600">Нет сигнала</span>`
      : view.projected ? '<span class="forecast-tag">Прогноз</span>' : "";

    card.innerHTML = `
      <div class="vehicle-card-header">
        <span class="route-badge" style="background:${routeColor(v.route)}${view.signalLost ? ";opacity:0.4" : ""}">${escapeHtml(v.route)}</span>
        <span class="vehicle-speed">${v.speed.toFixed(0)} км/ч</span>
        <span class="vehicle-board">#${escapeHtml(v.board_num)}</span>
        ${signalTag}
      </div>
      <div class="vehicle-stops">
        ${v.prev_stop ? `<div class="prev-stop-label">от: ${escapeHtml(v.prev_stop.name)}</div>` : ""}
        ${stopsHtml || '<span style="color:var(--text-muted)">на маршруте</span>'}
      </div>
    `;
    container.appendChild(card);
  }
}
