from datetime import UTC, datetime

import pytest

from app.core.stop_detector import _LAT_M
from tests.monitor_forecast import Monitor


def point(m):
    return 56.8 + m / _LAT_M, 60.6


def packet(at, m, *, forecast=False, stop=3):
    lat, lon = point(m)
    v = {
        "id": "tram",
        "route_id": 1,
        "direction": 0,
        "direction_status": "confirmed",
        "signal_lost": False,
        "speed": 36,
        "lat": lat,
        "lon": lon,
        "timestamp": datetime.fromtimestamp(at, UTC).isoformat(),
        "next_stops": [{"id": stop, "eta_seconds": 20}],
    }
    if forecast:
        v["forecast"] = {
            "path": [[0, lat, lon], [20, *point(m + 200)]],
            "valid_for_seconds": 60,
            "next_stops": [{"id": stop, "eta_seconds": 10}],
        }
    return v


@pytest.fixture
def monitor():
    lat, lon = point(300)
    return Monitor([{"id": 3, "lat": lat, "lon": lon}])


def test_deduplicate_and_match_nearest_fix_and_first_future_arrival(monitor):
    v = packet(100, 0, forecast=True)
    v["forecast"].update(
        speed_adjustment_mps=-2,
        eta_adjustment_seconds=3,
        reference_path=[[0, *point(0)], [20, *point(160)]],
        reference_eta_seconds=7,
    )
    monitor.observe(v, 120)
    monitor.observe(v, 121)
    monitor.observe(packet(110, 75), 125)
    monitor.observe(packet(121, 190), 135)
    monitor.observe(packet(132, 250), 145, collect=False)
    monitor.observe(packet(140, 280), 155, collect=False)
    report = monitor.report(35, final=True)
    assert report["counts"]["forecasts"] == report["counts"]["speed_adjusted"] == 1
    assert report["forecast_vehicles"] == 1
    assert report["counts"]["eta_adjusted"] == report["counts"]["distinct_arrivals"] == 1
    assert report["position_m"]["n"] == 1
    assert report["position_m"] == report["within_5s_m"]
    assert report["position_m"]["baseline_median"] == 190
    assert report["position_m"]["forecast_median"] == 10
    assert report["position_m"]["improved_pct"] == 100
    assert report["future_eta_s"]["baseline_median"] == 8
    assert report["future_eta_s"]["forecast_median"] == 2
    ref = report["reference_vs_forecast"]
    assert ref["position_m"]["baseline_median"] == 30
    assert ref["future_eta_s"]["baseline_median"] == 5


@pytest.mark.parametrize(
    "change",
    [
        {"direction": 1},
        {"route_id": 2},
        {"direction_status": "learning"},
        {"signal_lost": True},
    ],
)
def test_trip_interrupted_before_arrival(monitor, change):
    monitor.observe(packet(100, 0, forecast=True), 110)
    monitor.observe({**packet(115, 150), **change}, 125)
    monitor.observe(packet(125, 250), 135)
    assert not monitor.eta and not monitor.position


def test_skips_long_gaps_and_missed_or_already_completed_visits(monitor):
    monitor.observe(packet(100, 0, forecast=True), 110)
    monitor.observe(packet(221, 280), 230)
    assert not monitor.eta and not monitor.position
    monitor.observe(packet(300, 0, forecast=True), 320)
    monitor.observe(packet(315, 250), 330)
    assert monitor.counts["already_arrived_at_receipt"] == 1
    monitor.observe(packet(400, 0, forecast=True), 410)
    monitor.observe(packet(425, 280, stop=4), 450)
    monitor.observe(packet(430, 295), 455)
    assert not monitor.eta


def test_grace_completes_existing_forecasts_without_starting_new_ones(monitor):
    monitor.observe(packet(100, 0, forecast=True), 110)
    monitor.observe(packet(115, 140, forecast=True), 125, collect=False)
    too_soon = packet(125, 220)
    too_soon["next_stops"][0]["eta_seconds"] = 0
    monitor.observe(too_soon, 135, collect=False)
    assert not monitor.eta
    monitor.observe(packet(135, 250), 155, collect=False)
    assert monitor.eta == [(5, 15)]
    assert monitor.counts["forecasts"] == 1


def test_rejects_bad_anchor_and_stale_or_stationary_forecast(monitor):
    bad = packet(100, 0, forecast=True)
    bad["forecast"]["path"][0][1] += 0.001
    monitor.observe(bad, 110)
    monitor.observe({**packet(115, 0, forecast=True), "speed": 0}, 120)
    monitor.observe({**packet(130, 0, forecast=True), "signal_lost": True}, 135)
    monitor.observe(packet(180, 0, forecast=True), 245)
    assert monitor.counts["forecasts"] == 0
    assert monitor.counts["invalid_forecast"] == 3
    assert monitor.counts["bad_anchor"] == 1
    assert monitor.counts["expired_at_receipt"] == 1
    assert monitor.counts["lost_with_eta"] == 1
