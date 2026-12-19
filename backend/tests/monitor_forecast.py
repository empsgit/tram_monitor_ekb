"""Read-only live comparison. Run from backend with --base-url http://host:3000.

Collect new forecasts for one hour, then allow five minutes for later fixes.
Output consists of JSON summaries only. Each vehicle/ATIME is scored at most
once per metric. Arrival means the first actual GPS fix within the stop radius.
Only arrivals after receipt are timed. The reference_vs_forecast group uses
the previous formula as its baseline on paired samples with a reference.
"""

import argparse
import json
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from statistics import mean, median

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from app.core.journey_tracker import JourneyTracker
from app.core.stop_detector import _gps_dist_m


def interpolate(path, seconds):
    for (a, y, x), (b, yy, xx) in pairwise(path):
        if seconds <= b:
            t = (seconds - a) / (b - a)
            return y + t * (yy - y), x + t * (xx - x)
    return path[-1][1:]


def metrics(errors):
    if not errors:
        return {"n": 0}
    old, new = zip(*errors)
    return {
        "n": len(errors),
        "baseline_median": round(median(old), 2),
        "forecast_median": round(median(new), 2),
        "baseline_mean": round(mean(old), 2),
        "forecast_mean": round(mean(new), 2),
        "improved_pct": round(100 * mean(b < a for a, b in errors), 1),
        "tied_pct": round(100 * mean(b == a for a, b in errors), 1),
    }


@dataclass
class Prediction:
    observed: float
    received: float
    path: list
    stop: int
    eta: tuple[int, int] | None
    reference_path: list | None
    reference_eta: int | None
    best: tuple[float, float, float, float | None] | None = None


class Monitor:
    def __init__(self, stops):
        self.stops = {s["id"]: (s["lat"], s["lon"]) for s in stops}
        self.counts = Counter()
        self.last = {}
        self.forecast_ids = set()
        self.pending = defaultdict(list)
        self.position = []
        self.near = []
        self.eta = []
        self.reference_position = []
        self.reference_near = []
        self.reference_eta = []

    def finish_position(self, p):
        if p.best is not None:
            delta, old, new, reference = p.best
            self.position.append((old, new))
            if delta <= 5:
                self.near.append((old, new))
            if reference is not None:
                self.reference_position.append((reference, new))
                if delta <= 5:
                    self.reference_near.append((reference, new))
        p.path = []
        p.best = None

    def discard(self, vid):
        for p in self.pending.pop(vid, []):
            self.finish_position(p)
            self.counts["unmatched_eta"] += int(p.eta is not None)

    def settle(self, vid, at, gps, stop):
        keep = []
        arrivals = 0
        for p in self.pending[vid]:
            # Choose the later GPS sample nearest the prediction's receipt time.
            if p.path:
                dt, delta = at - p.observed, abs(at - p.received)
                if dt <= 60 and (p.best is None or delta < p.best[0]):
                    reference = _gps_dist_m(*gps, *interpolate(p.reference_path, dt)) if p.reference_path else None
                    p.best = (
                        delta,
                        _gps_dist_m(*gps, *p.path[0][1:]),
                        _gps_dist_m(*gps, *interpolate(p.path, dt)),
                        reference,
                    )
                if at >= p.received or dt >= 60:
                    self.finish_position(p)
            if p.eta is not None:
                if stop != p.stop:
                    self.counts["unmatched_eta"] += 1
                    p.eta = None
                elif _gps_dist_m(*gps, *self.stops[stop]) <= JourneyTracker.ARRIVAL_RADIUS:
                    actual = at - p.received
                    if actual > 0:
                        old, new = (abs(s - actual) for s in p.eta)
                        self.eta.append((old, new))
                        if p.reference_eta is not None:
                            self.reference_eta.append((abs(p.reference_eta - actual), new))
                        arrivals += 1
                    else:
                        self.counts["already_arrived_at_receipt"] += 1
                    p.eta = None
            if p.path or p.eta is not None:
                keep.append(p)
        self.counts["distinct_arrivals"] += int(arrivals > 0)
        self.pending[vid] = keep

    def observe(self, v, now, collect=True):
        vid, f = v["id"], v.get("forecast")
        route = (v["route_id"], v["direction"])
        if v["signal_lost"] or None in route or v["direction_status"] != "confirmed" or not v["timestamp"]:
            self.counts["invalid_forecast"] += int(bool(f))
            self.counts["lost_with_eta"] += int(
                v["signal_lost"] and any(s["eta_seconds"] is not None for s in v["next_stops"])
            )
            self.discard(vid)
            return
        at = datetime.fromisoformat(v["timestamp"]).timestamp()
        prev, ride = self.last.get(vid, (at - 1, route))
        if ride != route or at - prev > JourneyTracker.MAX_GAP_SECONDS:
            self.discard(vid)
        if at <= prev:
            self.counts["duplicate" if at == prev else "out_of_order"] += 1
            return
        if not 0 <= now - at <= JourneyTracker.FRESH_SECONDS:
            self.discard(vid)
            return
        self.last[vid] = at, route

        gps = v["lat"], v["lon"]
        stops = v["next_stops"]
        stop = stops[0]["id"] if stops else None
        self.settle(vid, at, gps, stop)
        if not collect or not f:
            return
        path = f["path"]
        bad_anchor = not path or tuple(path[0]) != (0, *gps)
        self.counts["bad_anchor"] += int(bad_anchor)
        if (
            v["speed"] <= 0
            or len(path) < 2
            or bad_anchor
            or not path[-1][0] <= f["valid_for_seconds"] <= 60
            or any(a[0] >= b[0] for a, b in pairwise(path))
            or not stops
            or [s["id"] for s in stops] != [s["id"] for s in f["next_stops"]]
        ):
            self.counts["invalid_forecast"] += 1
            return
        if now - at > f["valid_for_seconds"]:
            self.counts["expired_at_receipt"] += 1
            return
        self.counts["forecasts"] += 1
        self.forecast_ids.add(vid)
        self.counts["speed_adjusted"] += int(bool(f.get("speed_adjustment_mps")))
        self.counts["eta_adjusted"] += int(bool(f.get("eta_adjustment_seconds")))
        self.counts["adjusted"] += int(bool(f.get("speed_adjustment_mps") or f.get("eta_adjustment_seconds")))
        eta = stops[0]["eta_seconds"], f["next_stops"][0]["eta_seconds"]
        if (
            None in eta
            or stop not in self.stops
            or _gps_dist_m(*gps, *self.stops[stop]) <= JourneyTracker.ARRIVAL_RADIUS
        ):
            self.counts["ineligible_eta"] += 1
            eta = None
        self.pending[vid].append(
            Prediction(at, now, path, stop, eta, f.get("reference_path"), f.get("reference_eta_seconds"))
        )

    def report(self, elapsed, final=False):
        if final:
            for vid in list(self.pending):
                self.discard(vid)
        return {
            "elapsed_s": round(elapsed),
            "final": final,
            "forecast_vehicles": len(self.forecast_ids),
            "counts": dict(self.counts),
            "position_m": metrics(self.position),
            "within_5s_m": metrics(self.near),
            "future_eta_s": metrics(self.eta),
            "reference_vs_forecast": {
                "position_m": metrics(self.reference_position),
                "within_5s_m": metrics(self.reference_near),
                "future_eta_s": metrics(self.reference_eta),
            },
        }


def run(base_url, seconds, grace):
    base = base_url.rstrip("/")
    response = httpx.get(base + "/api/stops", timeout=15)
    response.raise_for_status()
    monitor = Monitor(response.json())
    start = time.monotonic()
    end = start + seconds + grace
    report_at = start + 300
    while time.monotonic() < end:
        try:
            with connect(
                base.replace("http", "ws", 1) + "/ws/vehicles",
                open_timeout=10,
                close_timeout=2,
                max_size=5_000_000,
            ) as ws:
                while (left := end - time.monotonic()) > 0:
                    packet = json.loads(ws.recv(timeout=min(30, left)))
                    now, tick = time.time(), time.monotonic()
                    # The initial snapshot may carry ETAs calculated before connection.
                    collect = packet["type"] == "update" and tick < start + seconds
                    monitor.counts["packets"] += 1
                    for v in packet["vehicles"]:
                        monitor.observe(v, now, collect)
                    for vid in monitor.pending.keys() - {v["id"] for v in packet["vehicles"]}:
                        monitor.discard(vid)
                    if tick >= report_at:
                        print(json.dumps(monitor.report(tick - start)), flush=True)
                        report_at = tick + 300
        except (OSError, WebSocketException):
            if time.monotonic() >= end:
                break
            monitor.counts["interruptions"] += 1
            for vid in list(monitor.pending):
                monitor.discard(vid)
            time.sleep(min(5, max(0, end - time.monotonic())))
    print(json.dumps(monitor.report(time.monotonic() - start, final=True)), flush=True)
    if not monitor.counts["packets"]:
        raise SystemExit("No WebSocket data received")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:3000")
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--grace", type=int, default=300)
    args = parser.parse_args()
    if args.seconds <= 0 or args.grace < 0:
        parser.error("--seconds must be positive and --grace non-negative")
    run(args.base_url, args.seconds, args.grace)
