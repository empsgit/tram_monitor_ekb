from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.eta_calculator import EtaCalculator
from app.core.forecast import Motion
from app.core.history import History
from tests.test_history_recording import START, catalog, confirmed, observe


def test_fallback_until_minimum_samples():
    t = confirmed()
    observe(t, 1.2, 80)
    j = t.states["tram"]
    history = History(AsyncMock())
    key = ("run", 1, j.version, 0, 1, 1, 13)
    history.stats[key] = (80, 100, 140, 4)
    assert EtaCalculator().predict(j, catalog()[0], history)[0][1]["eta_source"] == "fallback"
    history.stats[key] = (80, 100, 140, 5)
    estimates = EtaCalculator().predict(j, catalog()[0], history)
    assert estimates[0][1]["eta_source"] == "history"
    assert 79 <= estimates[0][1]["eta_seconds"] <= 81
    assert estimates[1][1]["eta_source"] == "mixed"


def test_stop_eta_zero_and_dwell_excluded_once_elapsed():
    t = confirmed()
    history = History(AsyncMock())
    j = t.states["tram"]
    before = EtaCalculator().predict(j, catalog()[0], history)
    observe(t, 1, 90, speed=0)
    after = EtaCalculator().predict(j, catalog()[0], history)
    assert after[0][1]["eta_seconds"] == 0
    assert before[1][1]["eta_seconds"] - after[1][1]["eta_seconds"] == 20


def test_fallback_does_not_cross_direction_or_version():
    h = History(AsyncMock())
    h.stats[("run", 1, "a", 0, 1, None, None)] = (80, 100, 140, 10)
    assert h.lookup("run", 1, "a", 0, 1, START) is not None
    assert h.lookup("run", 1, "b", 0, 1, START) is None
    assert h.lookup("run", 1, "a", 1, 1, START) is None


def test_time_buckets_follow_actual_departure_and_predicted_arrival():
    t = confirmed()
    observe(t, 1.2, 80)
    j = t.states["tram"]
    j.departure["departed_at"] = START + timedelta(minutes=59, seconds=55)
    j.observed_at = START + timedelta(hours=1, seconds=5)
    h = History(AsyncMock())
    h.stats["run", 1, j.version, 0, 1, 1, 13] = (80, 100, 140, 5)
    h.stats["dwell", 1, j.version, 0, 2, 1, 14] = (15, 25, 30, 5)
    h.stats["run", 1, j.version, 0, 2, 1, 14] = (60, 80, 100, 5)
    estimates = EtaCalculator().predict(j, catalog()[0], h)
    assert estimates[0][1]["eta_seconds"] == 80
    assert estimates[1][1]["eta_seconds"] == 80 + 25 + 80
    assert estimates[1][1]["eta_source"] == "history"


def test_forecast_smooths_calendar_quantiles_without_changing_default_lookup():
    history = History(AsyncMock())
    key = ("run", 1, "v1", 0, 1)
    history.stats[key + (None, None)] = (30, 60, 90, 120)
    history.stats[key + (None, 13)] = (45, 75, 105, 80)
    history.stats[key + ("weekday", 13)] = (60, 90, 120, 40)
    history.stats[key + ("weekend", 13)] = (90, 120, 150, 40)
    history.stats[key + (1, 13)] = (140, 170, 200, 4)
    # Tuesday at 13:00 local. The sparse exact group contributes nothing.
    assert history.lookup_forecast(*key, START) == pytest.approx((50, 80, 110, 40))
    history.stats[key + (1, 13)] = (140, 170, 200, 5)
    assert history.lookup_forecast(*key, START) == pytest.approx((60, 90, 120, 5))
    assert history.lookup(*key, START) == (140, 170, 200, 5)
    assert history.lookup_forecast(*key, START + timedelta(days=4)) == pytest.approx((65, 95, 125, 40))


def test_forecast_only_uses_qualified_samples_on_the_same_route_occurrence():
    h = History(AsyncMock())
    key = ("dwell", 1, "v1", 0, 1)
    h.stats[key + ("weekday", 13)] = (30, 60, 90, 7)
    assert h.lookup_forecast(*key, START) is None
    h.stats[key + ("weekday", 13)] = (30, 60, 90, 8)
    assert h.lookup_forecast(*key, START) == (30, 60, 90, 8)
    assert h.lookup_forecast(*key, START + timedelta(days=4)) is None
    assert h.lookup_forecast("dwell", 1, "v1", 1, 1, START) is None
    assert h.lookup_forecast("dwell", 1, "v2", 0, 1, START) is None
    assert h.lookup_forecast("dwell", 1, "v1", 0, 2, START) is None
    assert h.lookup_forecast("run", 1, "v1", 0, 1, START) is None


def test_projected_arrival_changes_local_day_and_hour_for_dwell_and_next_run():
    tracker = confirmed()
    observe(tracker, 1.2, 80)
    j = tracker.states["tram"]
    # 18:59:50 UTC on Friday is ten seconds before Saturday in Ekaterinburg.
    j.observed_at = START + timedelta(days=3, hours=10, minutes=59, seconds=50)
    j.departure["departed_at"] = j.observed_at
    h = History(AsyncMock())
    h.stats["run", 1, j.version, 0, 1, "weekday", 23] = (40, 80, 120, 8)
    h.stats["dwell", 1, j.version, 0, 2, "weekend", 0] = (15, 25, 30, 8)
    h.stats["run", 1, j.version, 0, 2, "weekend", 0] = (60, 80, 100, 8)
    estimates = EtaCalculator().predict(j, catalog()[0], h, Motion([(0, j.lat, j.lon)], 20))
    assert estimates[0][1]["eta_min_seconds"] == 10
    assert estimates[1][1]["eta_seconds"] == 20 + 25 + 80
    assert estimates[1][1]["eta_source"] == "history"
