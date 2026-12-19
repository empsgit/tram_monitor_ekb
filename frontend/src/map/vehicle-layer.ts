/** Keep actual fixes separate from the optional, time-limited forecast. */

import L from "leaflet";
import type { VehicleData } from "../services/ws-client";
import { beginCorrection, vehicleView, type Coord, type Correction, type VehicleView } from "../services/forecast";
import { escapeHtml } from "../ui/escape-html";

// Maximally distinct color palette (Kelly's colors + extras)
const COLORS = [
  "#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4",
  "#42d4f4", "#f032e6", "#bfef45", "#fabed4", "#469990",
  "#dcbeff", "#9A6324", "#800000", "#aaffc3", "#808000",
  "#000075", "#a9a9a9", "#ffe119", "#ffd8b1", "#00CED1",
  "#ff6eb4", "#ff4500", "#1abc9c", "#8b0000",
];

export function routeColor(routeNum: string): string {
  const num = parseInt(routeNum, 10);
  if (!isNaN(num)) {
    return COLORS[num % COLORS.length];
  }
  let hash = 0;
  for (let i = 0; i < routeNum.length; i++) {
    hash = routeNum.charCodeAt(i) + ((hash << 5) - hash);
  }
  return COLORS[Math.abs(hash) % COLORS.length];
}

function createIcon(routeNum: string, signalLost = false): L.DivIcon {
  const color = routeColor(routeNum);
  const opacity = signalLost ? "0.4" : "1";
  return L.divIcon({
    className: "",
    iconSize: [32, 32],
    iconAnchor: [16, 16],
    html: `
      <div class="tram-marker" style="background:${color};opacity:${opacity}">
        <span class="tram-arrow"></span>
        <span class="tram-label">${escapeHtml(routeNum)}</span>
      </div>
    `,
  });
}

interface TrackedVehicle {
  marker: L.Marker;
  gps?: L.CircleMarker;
  trail?: L.Polyline;
  data: VehicleData;
  heading: number;
  angle?: number;
  position: Coord;
  pixel?: L.Point;
  pathIndex?: number;
  correction?: Correction;
  projected: boolean;
  signalLost: boolean;
}

function heading(from: [number, number], to: [number, number], previous: number): number {
  const dLat = to[0] - from[0];
  const dLon = (to[1] - from[1]) * Math.cos(to[0] * Math.PI / 180);
  if (Math.abs(dLat) + Math.abs(dLon) < 0.00001) return previous;
  return (Math.atan2(dLon, dLat) * 180 / Math.PI + 360) % 360;
}

const VEHICLE_PANE = "vehiclePane";
const GPS_PANE = "gpsPane";
const fixTime = new Intl.DateTimeFormat("ru", { timeZone: "Asia/Yekaterinburg", timeStyle: "medium" });

export class VehicleLayer {
  onExpiry?: () => void;
  private tracked = new Map<string, TrackedVehicle>();
  private layerGroup: L.LayerGroup;
  private timer?: number;
  private frame?: number;
  private moving = new Set<TrackedVehicle>();
  private reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  private zooming = false;
  private forecastEnabled = false;
  private highlightedVehicleIds = new Set<string>();

  constructor(private readonly map: L.Map) {
    map.createPane(GPS_PANE).style.zIndex = "410";
    map.createPane(VEHICLE_PANE).style.zIndex = "420";
    this.layerGroup = L.layerGroup().addTo(map);
    map.on("zoomstart", () => { this.zooming = true; });
    map.on("zoomend", () => {
      this.zooming = false;
      this.refresh();
    });
  }

  setHighlightedVehicles(vehicleIds: Set<string>): void {
    this.highlightedVehicleIds = new Set(vehicleIds);
    for (const [id, tv] of this.tracked) {
      tv.marker.getElement()?.querySelector(".tram-marker")
        ?.classList.toggle("tram-target", vehicleIds.has(id));
    }
  }

  update(vehicles: VehicleData[], forecastEnabled: boolean): void {
    const smooth = forecastEnabled && this.forecastEnabled && !this.reducedMotion.matches &&
      !document.hidden && !this.zooming;
    this.forecastEnabled = forecastEnabled;
    const now = Date.now();
    const seen = new Set<string>();
    for (const v of vehicles) {
      seen.add(v.id);
      let tv = this.tracked.get(v.id);
      if (!tv) {
        const marker = L.marker([v.lat, v.lon], {
          icon: createIcon(v.route, v.signal_lost),
          pane: VEHICLE_PANE,
        }).bindPopup("", { autoPan: false }).addTo(this.layerGroup);
        tv = { marker, data: v, position: [v.lat, v.lon], heading: v.course,
          projected: false, signalLost: v.signal_lost };
        this.tracked.set(v.id, tv);
      } else {
        const prev = tv.data;
        if (!smooth || prev.route_id !== v.route_id || prev.route !== v.route || prev.direction !== v.direction) {
          tv.correction = undefined;
        } else if (prev.timestamp !== v.timestamp) {
          tv.correction = beginCorrection(prev, tv.position, v, now);
        }
        if (prev.route !== v.route) {
          tv.heading = v.course;
          tv.marker.setIcon(createIcon(v.route, v.signal_lost));
        } else if (v.speed > 0) {
          // Only derive a heading from consecutive real observations.
          tv.heading = heading([prev.lat, prev.lon], [v.lat, v.lon], tv.heading);
        }
        tv.data = v;
      }
      this.render(tv, now, true);
    }
    for (const [id, tv] of this.tracked) {
      if (!seen.has(id)) {
        this.moving.delete(tv);
        this.clearTrail(tv);
        this.layerGroup.removeLayer(tv.marker);
        this.tracked.delete(id);
      }
    }

    if (this.timer === undefined && this.tracked.size) {
      this.timer = window.setInterval(() => this.refresh(), 1000);
    } else if (!this.tracked.size) {
      window.clearInterval(this.timer);
      this.timer = undefined;
    }
    this.scheduleFrame();
  }

  private scheduleFrame(): void {
    if (!this.moving.size || this.reducedMotion.matches || document.hidden || this.zooming) {
      if (this.frame !== undefined) window.cancelAnimationFrame(this.frame);
      this.frame = undefined;
    } else if (this.frame === undefined) {
      this.frame = window.requestAnimationFrame(() => {
        this.frame = undefined;
        this.refresh(false);
      });
    }
  }

  // One animation clock for the fleet. Only the slower expiry check scans parked trams.
  refresh(all = true): void {
    if (document.hidden || this.zooming) return;
    const now = Date.now();
    let expired = false;
    for (const tv of all ? this.tracked.values() : this.moving) {
      if (tv.signalLost) continue;
      const wasProjected = tv.projected;
      this.render(tv, now, false);
      expired ||= wasProjected !== tv.projected || tv.signalLost;
    }
    if (expired) this.onExpiry?.();
    this.scheduleFrame();
  }

  private render(tv: TrackedVehicle, now: number, updated: boolean): void {
    const v = tv.data;
    if (tv.correction && (now >= tv.correction.start + tv.correction.duration || this.reducedMotion.matches)) {
      tv.correction = undefined;
    }
    const view = vehicleView(v, this.forecastEnabled, now, tv.correction);
    const changed = view.projected !== tv.projected || view.signalLost !== tv.signalLost;
    if (!updated && !changed && !view.projected) return;
    if (view.moving) this.moving.add(tv);
    else this.moving.delete(tv);
    if (!view.projected) tv.correction = undefined;
    if (view.signalLost !== tv.signalLost) tv.marker.setIcon(createIcon(v.route, view.signalLost));
    tv.projected = view.projected;
    tv.signalLost = view.signalLost;
    tv.position = view.position;

    // Leaflet rounds layer coordinates to whole pixels. Retain the fraction on
    // the icon without interfering with Leaflet's own pan and zoom transform.
    const point = view.projected ? this.map.project(view.position) : undefined;
    const pixel = point?.round();
    const icon = tv.marker.getElement();
    if (icon) icon.style.translate = point && pixel ? `${point.x - pixel.x}px ${point.y - pixel.y}px` : "";
    const index = view.trail.length - 1;
    if (!updated && !changed && view.moving && pixel && tv.pixel?.equals(pixel) && tv.pathIndex === index) return;
    tv.pixel = pixel;
    tv.pathIndex = index;

    let course = tv.heading;
    if (view.projected) {
      if (!tv.gps) {
        tv.gps = L.circleMarker([v.lat, v.lon], {
          pane: GPS_PANE, interactive: false, radius: 5, color: "#fff",
          weight: 2, fillColor: "#1e293b", fillOpacity: 1,
        }).addTo(this.layerGroup);
        tv.trail = L.polyline(view.trail, {
          pane: GPS_PANE, interactive: false, color: "#1e293b", weight: 2, dashArray: "4 4",
        }).addTo(this.layerGroup);
      }
      if (updated) tv.gps.setLatLng([v.lat, v.lon]);
      tv.trail?.setLatLngs(view.trail);
      const [, lat, lon] = v.forecast!.path[index];
      course = heading(view.trail[index - 1], [lat, lon], course);
      if (tv.angle !== undefined) {
        const delta = (course - tv.angle) * Math.PI / 180;
        course = tv.angle + Math.atan2(Math.sin(delta), Math.cos(delta)) * 180 / Math.PI;
      }
    } else {
      this.clearTrail(tv);
    }

    tv.marker.setLatLng(view.position);
    tv.angle = course;
    const inner = icon?.querySelector<HTMLElement>(".tram-marker");
    const label = icon?.querySelector<HTMLElement>(".tram-label");
    if (inner) {
      inner.classList.toggle("tram-forecast", view.projected);
      inner.classList.toggle("tram-target", this.highlightedVehicleIds.has(v.id));
      inner.style.transform = `rotate(${course}deg)`;
    }
    if (label) label.style.transform = `rotate(${-course}deg)`;
    if (updated || changed) tv.marker.setPopupContent(this.popupHtml(v, view));
  }

  private clearTrail(tv: TrackedVehicle): void {
    if (tv.gps) this.layerGroup.removeLayer(tv.gps);
    if (tv.trail) this.layerGroup.removeLayer(tv.trail);
    tv.gps = undefined;
    tv.trail = undefined;
  }

  private popupHtml(v: VehicleData, view: VehicleView): string {
    const stops = view.stops.slice(0, 3).map((ns, i) => {
      const eta = !view.signalLost && ns.eta_seconds != null
        ? `<span class="eta-badge">${ns.eta_seconds < 60 ? "&lt;1" : "~" + Math.ceil(ns.eta_seconds / 60)} мин</span>`
        : "";
      const style = i === 0 ? "font-weight:600;color:#16a34a" : "color:#6b7280";
      return `<div style="${style}">${escapeHtml(ns.name)} ${eta}</div>`;
    }).join("");
    const observed = Date.parse(v.timestamp ?? "");
    const gps = this.forecastEnabled && Number.isFinite(observed)
      ? `<div class="gps-fix">GPS в ${fixTime.format(observed)} · ${v.lat.toFixed(5)}, ${v.lon.toFixed(5)}</div>` : "";
    return `
      <div style="font-family:sans-serif;font-size:13px;min-width:180px">
        <b>Маршрут ${escapeHtml(v.route)}</b> <span style="color:#6b7280">(${escapeHtml(v.board_num)})</span><br/>
        <span style="color:#6b7280">Скорость: ${v.speed.toFixed(0)} км/ч</span>
        ${view.signalLost ? '<div style="color:#dc2626">Нет сигнала</div>' : ""}
        ${view.projected ? '<div class="forecast-tag">Прогноз по движению</div>' : ""}
        ${gps}
        ${v.prev_stop ? `<div style="margin-top:4px;color:#6b7280">От: ${escapeHtml(v.prev_stop.name)}</div>` : ""}
        ${stops ? `<div style="margin-top:4px;border-top:1px solid #e0e0e0;padding-top:4px;font-size:12px">${stops}</div>` : ""}
      </div>
    `;
  }

  clear(): void {
    window.clearInterval(this.timer);
    this.timer = undefined;
    this.moving.clear();
    this.scheduleFrame();
    this.layerGroup.clearLayers();
    this.tracked.clear();
  }
}
