"""Short-lived errors of the unadjusted model, labelled only by real fixes."""

from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from app.core.journey_tracker import Journey
from app.core.segment_path import SegmentPath

WINDOW = timedelta(minutes=90)
MIN_SAMPLES = 5
MAX_SAMPLES = 80


@dataclass(frozen=True)
class Target:
    trip: str
    index: int
    at: datetime
    group: tuple
    expected: float
    start_m: float = 0.0


class Calibration:
    def __init__(self):
        self.errors: dict[tuple, deque[tuple[datetime, float]]] = {}
        self.speed_targets: dict[str, Target] = {}
        self.arrival_targets: dict[str, Target] = {}
        self.counts = Counter()

    def discard(self, vid: str) -> None:
        self.speed_targets.pop(vid, None)
        self.arrival_targets.pop(vid, None)

    def _record(self, target: Target, now: datetime, actual: float) -> None:
        rows = self.errors.setdefault(target.group, deque(maxlen=MAX_SAMPLES))
        rows.append((now, actual - target.expected))
        self.counts[target.group[0]] += 1

    def observe(self, vid: str, j: Journey, segment: SegmentPath | None, now: datetime) -> None:
        """Settle a speed once at the next fix and an ETA once at the actual visit."""
        if not j.observed_at or j.observed_at > now or j.direction is None:
            self.discard(vid)
            return
        speed = self.speed_targets.pop(vid, None)
        if (speed and segment and not j.visit and
                (speed.trip, speed.index) == (j.trip_id, j.passed)):
            dt = (j.observed_at - speed.at).total_seconds()
            along = segment.project(j.lat, j.lon)
            if along is not None and 5 <= dt <= 45:
                measured = (along - speed.start_m) / dt
                if -0.5 <= measured <= 25:
                    self._record(speed, now, max(0.0, measured))

        arrival = self.arrival_targets.get(vid)
        if not arrival:
            return
        elapsed = (j.observed_at - arrival.at).total_seconds()
        if (arrival.trip, arrival.index) != (j.trip_id, j.passed) or not 0 < elapsed <= 300:
            self.arrival_targets.pop(vid)
        elif j.visit:
            self.arrival_targets.pop(vid)
            if (j.visit["stop_index"] == arrival.index + 1 and j.visit["quality"] == "valid"
                    and j.visit["arrived_at"] == j.observed_at):
                self._record(arrival, now, elapsed)

    def _bias(self, group: tuple, now: datetime, cap: float) -> float:
        rows = self.errors.get(group)
        if not rows:
            return 0.0
        while rows and rows[0][0] < now - WINDOW:
            rows.popleft()
        values = [value for at, value in rows if at <= now]
        n = len(values)
        if n < MIN_SAMPLES:
            return 0.0
        error = median(values)
        return max(-cap, min(cap, error)) * n / (n + MIN_SAMPLES)

    def predict(self, vid: str, j: Journey, now: datetime, start: float, remaining: float,
                measured: float, speed: float, eta: float) -> tuple[float, float]:
        """Keep uncorrected targets to avoid learning our own correction."""
        assert j.observed_at is not None
        route = j.route_id, j.version, j.direction
        # Compare similar acceleration/braking and approaches to a stop.
        trend = round(max(-2, min(2, j.speed / 3.6 - measured)))
        speed_group = ("speed", *route, remaining < 100, trend)
        eta_group = ("arrival", *route)
        self.speed_targets.setdefault(vid, Target(j.trip_id, j.passed, j.observed_at, speed_group, speed, start))
        # Only the first eligible prediction on each approach contributes to ETA.
        self.arrival_targets.setdefault(vid, Target(j.trip_id, j.passed, j.observed_at, eta_group, eta))
        dv = self._bias(speed_group, now, 2.5)
        dt = self._bias(eta_group, now, 30) * 0.65
        return max(-0.4 * speed, min(0.4 * speed, dv)), max(-0.4 * eta, dt)

    def prune(self, now: datetime) -> None:
        self.errors = {k: v for k, v in self.errors.items() if v and v[-1][0] >= now - WINDOW}
