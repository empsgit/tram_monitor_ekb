"""Replay accepted fixes through the same snapshot used by REST and WebSocket."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.core.ettu_client import RawVehicle
from app.core.forecast import HORIZON_SECONDS, MAX_DISTANCE_M
from app.core.journey_tracker import JourneyTracker, route_version
from app.core.segment_path import SegmentPath
from app.core.stop_detector import _gps_dist_m
from app.core.vehicle_tracker import VehicleTracker
from app.schemas.vehicle import StopArrival, VehicleState
from tests.test_history_recording import START, catalog


@pytest.fixture
def tracker(monkeypatch):
    monkeypatch.setattr(settings, "history_recording_enabled", True)
    tr = VehicleTracker(AsyncMock(), AsyncMock(), AsyncMock())
    tr._route_num_to_id = {"1": 1}
    tr.stop_detector._stops = {1: catalog()}
    tr._route_versions = {1: route_version(catalog())}
    tr._segment_paths[1] = {
        (d, i): SegmentPath([(a.lat, a.lon), (b.lat, b.lon)])
        for d, stops in catalog().items()
        for i, (a, b) in enumerate(zip(stops, stops[1:]))
    }
    return tr


def fix(tr, position, seconds, speed=36, delay=0, lon=60.6):
    at = START + timedelta(seconds=seconds)
    now = at + timedelta(seconds=delay)
    raw = RawVehicle("tram", "123", "1", 56.84 + .005 * position, lon,
                     speed, 180, True, 0, atime_utc=at)
    state = tr._process_vehicle(raw, now=now)
    tr.current_states[state.id] = state
    age = (now - tr._last_seen[state.id]).total_seconds()
    state.signal_lost = age > JourneyTracker.FRESH_SECONDS
    tr._vehicle_data_age[state.id] = age
    tr._rebuild_stop_arrivals_snapshot()
    return state


def moving(tr):
    assert fix(tr, 0, 0).forecast is None
    assert fix(tr, 1, 60).forecast is None
    return fix(tr, 1.25, 75, delay=10)


def test_real_position_is_immutable_and_eta_is_opt_in(tracker, monkeypatch):
    state = moving(tracker)
    serialized = VehicleState.model_validate_json(state.model_dump_json())
    forecast = serialized.forecast
    assert forecast.path[0] == (0, state.lat, state.lon)
    duration, lat, lon = forecast.path[-1]
    assert lat > state.lat and duration <= HORIZON_SECONDS
    assert _gps_dist_m(state.lat, state.lon, lat, lon) == pytest.approx(MAX_DISTANCE_M)
    assert len(tracker.history.positions) == 3
    last = tracker.history.positions[("tram", START + timedelta(seconds=75))]
    assert (last["lat"], last["lon"]) == (state.lat, state.lon)
    assert tracker.journeys.states["tram"].passed == 1
    assert not tracker.history.segments
    # Both displays subtract the source delay once, and use the same ETA at poll time.
    clock = tracker._stop_arrivals_updated_monotonic
    monkeypatch.setattr("app.core.vehicle_tracker.time.monotonic", lambda: clock)
    normal = StopArrival(**tracker.get_vehicles_for_stop(2)[0])
    adjusted = StopArrival(**tracker.get_vehicles_for_stop(2, forecast=True)[0])
    assert not normal.gps_adjusted and adjusted.gps_adjusted
    assert adjusted.timestamp == normal.timestamp == state.timestamp
    assert normal.eta_seconds == state.next_stops[0].eta_seconds
    assert adjusted.eta_seconds == forecast.next_stops[0].eta_seconds < normal.eta_seconds
    assert adjusted.eta_min_seconds <= adjusted.eta_seconds <= adjusted.eta_max_seconds
    assert tracker.get_vehicles_for_stop(3, forecast=True)[0]["eta_seconds"] == forecast.next_stops[1].eta_seconds
    tracker._stop_arrivals_updated_monotonic -= 3
    assert tracker.get_vehicles_for_stop(2, forecast=True)[0]["eta_seconds"] == adjusted.eta_seconds - 3
    tracker._stop_arrivals_updated_monotonic -= 50
    assert not tracker.get_vehicles_for_stop(2, forecast=True)[0]["gps_adjusted"]
    tracker._stop_arrivals_updated_monotonic -= 60
    assert tracker.get_vehicles_for_stop(2, forecast=True)[0]["eta_seconds"] is None


def test_calendar_profile_changes_only_the_opt_in_motion_and_arrivals(tracker):
    state = moving(tracker)
    default_stops = state.next_stops.copy()
    before = state.forecast
    version = tracker._route_versions[1]
    tracker.history.stats["run", 1, version, 0, 1, "weekday", 13] = (100, 145, 180, 8)
    tracker.history.stats["dwell", 1, version, 0, 2, "weekday", 13] = (30, 45, 55, 8)
    tracker.history.stats["run", 1, version, 0, 2, "weekday", 13] = (60, 80, 100, 8)
    tracker._rebuild_stop_arrivals_snapshot()
    after = state.forecast
    assert after.path[0] == before.path[0] == (0, state.lat, state.lon)
    assert after.path[-1][0] > before.path[-1][0]
    assert after.next_stops[0].eta_seconds > before.next_stops[0].eta_seconds
    assert after.next_stops[1].eta_seconds == after.next_stops[0].eta_seconds + 45 + 80
    assert state.next_stops == default_stops


def test_projection_reanchors_on_new_fix_and_never_passes_next_stop(tracker):
    moving(tracker)
    state = fix(tracker, 1.45, 90, lon=60.6001)
    assert state.forecast.path[0] == (0, state.lat, 60.6001)
    state = fix(tracker, 1.75, 110)
    _, lat, lon = state.forecast.path[-1]
    stop = catalog()[0][2]
    assert _gps_dist_m(lat, lon, stop.lat, stop.lon) == pytest.approx(JourneyTracker.ARRIVAL_RADIUS)
    assert state.prev_stop.id == 1
    arrived = fix(tracker, 2, 130, speed=0)
    assert arrived.forecast is None
    assert arrived.next_stops[0].eta_seconds == 0
    assert len(tracker.history.segments) == 1


@pytest.mark.parametrize("position,seconds,speed,delay,lon", [
    (1.3, 85, 0, 0, 60.6),       # stopped
    (1.25, 85, 25, 0, 60.6),     # unchanged coordinates despite speed
    (1.2, 85, 25, 0, 60.6),      # backwards
    (1.35, 85, 25, 0, 60.601),   # far from this segment
    (1.35, 85, 25, 61, 60.6),    # too old
    (1.35, 85, 25, -5, 60.6),    # future timestamp
    (1.6, 140, 25, 0, 60.6),     # long interval
    (15, 85, 25, 0, 60.6),       # rejected jump
])
def test_uncertain_motion_falls_back_to_gps(tracker, position, seconds, speed, delay, lon):
    moving(tracker)
    assert fix(tracker, position, seconds, speed, delay, lon).forecast is None
    assert not tracker.get_vehicles_for_stop(2, forecast=True)[0]["gps_adjusted"]


def test_repeated_atime_never_renews_horizon(tracker):
    first = moving(tracker)
    start = first.forecast.path[0]
    assert fix(tracker, 1.6, 75, delay=40).forecast.path[0] == start
    assert fix(tracker, 1.6, 75, delay=61).forecast is None
    stale = fix(tracker, 1.6, 75, delay=121)
    assert stale.signal_lost and stale.forecast is None
    assert all(s.eta_seconds is None for s in stale.next_stops)
    assert len(tracker.history.positions) == 3


def test_reverse_motion_and_history_work_without_recording(tracker, monkeypatch):
    monkeypatch.setattr(settings, "history_recording_enabled", False)
    fix(tracker, 4, 0)
    fix(tracker, 3, 60)
    state = fix(tracker, 2.75, 75)
    assert state.forecast.path[-1][1] < state.lat
    default = state.forecast.next_stops[0]
    assert default.eta_source == "fallback"
    tracker.history.stats["run", 1, tracker._route_versions[1], 1, 1, None, None] = (100, 145, 180, 11)
    tracker._rebuild_stop_arrivals_snapshot()
    historical = state.forecast.next_stops[0]
    assert historical.eta_source == "history"
    assert historical.eta_seconds > default.eta_seconds
    assert not tracker.history.positions
