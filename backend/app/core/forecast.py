"""Short-lived motion from two real fixes on one directed ETTU segment."""

from dataclasses import dataclass
from datetime import datetime

from app.core.history import History
from app.core.journey_tracker import Journey, JourneyTracker
from app.core.segment_path import SegmentPath

HORIZON_SECONDS = 60
MAX_DISTANCE_M = 200


@dataclass(frozen=True)
class Motion:
    # Elapsed seconds since ATIME, latitude, longitude. Never feed these to observe().
    path: list[tuple[float, float, float]]
    seconds_to_stop: float


def run_start(journey: Journey) -> datetime:
    if journey.departure and journey.departure["stop_index"] == journey.passed:
        return journey.departure["departed_at"]
    assert journey.observed_at is not None
    return journey.observed_at


def predict_motion(journey: Journey, segment: SegmentPath | None, history: History,
                   age: float) -> Motion | None:
    if (not segment or journey.direction is None or journey.visit or not journey.observed_at
            or not journey.previous_fix or not 0 <= age <= HORIZON_SECONDS
            or not 3 <= journey.speed <= 90):
        return None

    at, lat, lon = journey.previous_fix
    dt = (journey.observed_at - at).total_seconds()
    if not 0 < dt <= HORIZON_SECONDS:
        return None
    before = segment.project(lat, lon)
    current = segment.project(journey.lat, journey.lon)
    if before is None or current is None or current - before < 8:
        return None
    measured = (current - before) / dt
    if not 1 <= measured <= 25:
        return None

    # The samples run from observed exit to entry, not between stop centres.
    remaining = segment.length_m - current - JourneyTracker.ARRIVAL_RADIUS
    if remaining <= 0:
        return None
    run = history.lookup("run", journey.route_id, journey.version, journey.direction,
                         journey.passed, run_start(journey))
    run_length = segment.length_m - JourneyTracker.DEPARTURE_RADIUS - JourneyTracker.ARRIVAL_RADIUS
    typical = max(1.0, min(18.0, run_length / run[1])) if run and run_length > 0 else 5.0
    speed = 0.5 * measured + 0.25 * (journey.speed / 3.6) + 0.25 * typical
    distance = min(remaining, MAX_DISTANCE_M, speed * HORIZON_SECONDS)
    # Start on the actual GPS fix. Ease a small sideways offset into the track
    # instead of jumping to the nearest vertex when a new fix arrives.
    _, snapped_lat, snapped_lon = segment.ahead(0, current)[-1]
    path = [(0.0, journey.lat, journey.lon)]
    for metres, lat, lon in segment.ahead(current, distance):
        offset = max(0.0, 1 - metres / 60)
        path.append((metres / speed, lat + offset * (journey.lat - snapped_lat),
                     lon + offset * (journey.lon - snapped_lon)))
    # Only use current movement within the projection horizon.
    return Motion(path, distance / speed + (remaining - distance) / typical)
