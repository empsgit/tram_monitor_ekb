import asyncio
from datetime import timedelta
from unittest.mock import Mock

import pytest

from app.config import settings
from app.core.calibration import MAX_SAMPLES, MIN_SAMPLES, WINDOW, Calibration
from app.core.forecast import predict_motion
from app.core.journey_tracker import Journey
from app.core.segment_path import SegmentPath
from app.core.stop_detector import _LAT_M
from tests.test_history_recording import START, catalog, route_version


def journey(n, **kwargs):
    return Journey(route_id=1, version="v1", direction=0, passed=1, trip_id=str(n),
                   observed_at=START, speed=18, lat=56.84, lon=60.6, **kwargs)


def predict(cal, j, now=START, eta=55):
    return cal.predict("tram", j, now, 0, 300, 5, 6, eta)


def train(cal, n):
    segment = SegmentPath([(56.84, 60.6), (56.85, 60.6)])
    for i in range(n):
        j = journey(i)
        predict(cal, j)
        # A second snapshot of the same fix cannot change the training target.
        predict(cal, j, eta=20)
        j.observed_at = START + timedelta(seconds=15)
        j.lat += 60 / _LAT_M
        cal.observe("tram", j, segment, j.observed_at)
        # Later forecasts still give a single arrival label per visit.
        predict(cal, j, j.observed_at, eta=5)
        j.observed_at = START + timedelta(seconds=75)
        j.visit = {"stop_index": 2, "quality": "valid", "arrived_at": j.observed_at}
        cal.observe("tram", j, segment, j.observed_at)
        cal.observe("tram", j, segment, j.observed_at)


def test_learn_only_from_actual_outcomes_with_partial_corrections():
    cal = Calibration()
    train(cal, MIN_SAMPLES - 1)
    now = START + timedelta(seconds=100)
    probe = journey("next")
    assert predict(cal, probe, now) == (0, 0)
    cal.discard("tram")
    train(cal, 1)
    assert cal.counts == {"speed": MIN_SAMPLES, "arrival": MIN_SAMPLES}
    speed, delay = predict(cal, probe, now)
    assert speed == pytest.approx(-1)
    assert delay == pytest.approx(6.5)
    assert all(v == 20 for _, v in cal.errors["arrival", 1, "v1", 0])
    assert predict(cal, probe, now + WINDOW) == (0, 0)
    cal.prune(now + WINDOW)
    assert not cal.errors


def test_robust_bounded_window_and_separate_route_direction_version():
    cal = Calibration()
    train(cal, MAX_SAMPLES + 8)
    assert all(len(q) == MAX_SAMPLES for q in cal.errors.values())
    probe = journey("next")
    now = START + timedelta(minutes=3)
    cal.errors["arrival", 1, "v1", 0].append((now, 200))
    assert 0 < predict(cal, probe, now)[1] < 13
    for key, value in (("version", "v2"), ("direction", 1), ("route_id", 9)):
        other = journey("unrelated")
        setattr(other, key, value)
        assert predict(cal, other, now) == (0, 0)
    probe.speed = 35
    assert predict(cal, probe, now)[0] == 0


@pytest.mark.parametrize("reason", ["gap", "new_trip", "skipped", "future", "expired"])
def test_rejected_feedback_does_not_change_model(reason):
    cal = Calibration()
    j = journey(1)
    predict(cal, j)
    j.observed_at = START + timedelta(seconds=320 if reason == "expired" else 45)
    j.visit = {"stop_index": 2, "quality": "valid", "arrived_at": j.observed_at}
    if reason == "gap":
        j.visit["quality"] = "gap"
    if reason == "new_trip":
        j.trip_id = "other"
    if reason == "skipped":
        j.passed = 2
        j.visit["stop_index"] = 3
    cal.observe("tram", j, None, START if reason == "future" else j.observed_at)
    assert not cal.errors and not cal.counts
    assert not cal.speed_targets and not cal.arrival_targets


def test_replay_warms_only_calibration_and_preserves_reference(monkeypatch):
    from app.core.vehicle_tracker import VehicleTracker

    tr = VehicleTracker(None, None, Mock())
    stops = catalog()
    tr.stop_detector._stops = {1: stops}
    version = route_version(stops)
    tr._route_versions[1] = version
    path = SegmentPath([(s.lat, s.lon) for s in stops[0][1:3]])
    tr._segment_paths[1] = {(0, 1): path}
    rows = []
    for seconds, pos in [(0, 0), (60, 1), (80, 1.2), (100, 1.3), (190, 2)]:
        at = START + timedelta(seconds=seconds)
        for i in range(8):
            rows.append({
                "vehicle_id": str(i), "route_id": 1, "route_version": "old" if i == 6 else version,
                "direction": 1 if i == 7 else 0, "quality": "accepted", "observed_at": at,
                "received_at": at, "lat": 56.84 + .005 * pos, "lon": 60.6, "speed": 20,
            })
    model = tr._replay_calibration(rows)
    assert model.counts == {"speed": 6, "arrival": 6}
    assert not model.speed_targets and not model.arrival_targets
    assert not tr.journeys.states and not tr.current_states
    assert not tr.history.positions and not tr.history.visits and not tr.history.segments
    at = START + timedelta(seconds=300)
    j = Journey(1, version, direction=0, passed=1, observed_at=at,
                previous_fix=(at - timedelta(seconds=20), 56.845, 60.6),
                lat=56.846, lon=60.6, speed=20)
    baseline = predict_motion(j, path, tr.history, 10)
    adjusted = predict_motion(j, path, tr.history, 10, calibration=model, vehicle_id="live")
    assert adjusted.speed_adjustment_mps < 0 and adjusted.eta_adjustment_seconds > 0
    assert adjusted.path[0] == (0, j.lat, j.lon)
    assert adjusted.reference_path == baseline.path
    assert adjusted.reference_eta(10) == round(baseline.seconds_to_stop) - 10
    assert adjusted.path[-1][0] <= 60
    monkeypatch.setattr(settings, "history_recording_enabled", False)
    asyncio.run(tr.restore_calibration())
    tr.session_factory.assert_not_called()
