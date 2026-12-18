import pytest

from app.core.segment_path import SegmentPath, build_segment_paths
from app.core.stop_detector import _LAT_M, _LON_M


def point(east, north):
    return 56.84 + north / _LAT_M, 60.6 + east / _LON_M


def entry(order, east, north, stop_id=None, direction=0):
    lat, lon = point(east, north)
    return dict(order=order, direction=direction, id=stop_id, name=str(stop_id) if stop_id else "",
                lat=lat, lon=lon)


def test_ordered_waypoints_and_repeated_stops_are_direction_specific():
    paths = build_segment_paths([
        entry(4, 100, 100, 12), entry(1, 0, 0, 11),
        entry(0, 100, 100, 12, 1), entry(1, 0, 0, 11, 1),
        entry(2, 0, 100), entry(3, 0, 100), entry(5, 0, 0, 11),
        entry(6, 250, 0, 13),
    ])
    assert set(paths) == {(0, 0), (0, 1), (0, 2), (1, 0)}
    assert paths[0, 0].length_m == pytest.approx(200)
    assert paths[0, 2].length_m == pytest.approx(250)
    assert paths[1, 0].project(*point(75, 75)) == pytest.approx(25 * 2**0.5)


def test_path_gaps_and_invalid_points_do_not_shift_later_indices():
    paths = build_segment_paths([
        entry(0, 0, 0, 1), entry(2, 100, 0, 2),
        entry(3, 100, 0, 3), entry(4, float("nan"), 40),
        entry(5, 200, 0, 4), entry(6, 300, 0, 5),
    ])
    assert set(paths) == {(0, 3)}


def test_forward_projection_follows_bend_and_stops_at_destination():
    path = SegmentPath([point(0, 0), point(0, 100), point(100, 100)])
    start = path.project(*point(12, 65))
    assert start == pytest.approx(65)
    ahead = path.ahead(start, 90)
    assert len(ahead) == 2
    assert ahead[0] == pytest.approx((35, *point(0, 100)), abs=1e-7)
    assert ahead[1] == pytest.approx((90, *point(55, 100)), abs=1e-7)
    assert path.ahead(start, 250)[-1] == pytest.approx((135, *point(100, 100)), abs=1e-7)
    assert len(path.ahead(0, 100)) == 1
    assert len(path.ahead(100, 20)) == 1
    assert path.ahead(path.length_m, 50) == []
    assert path.ahead(start, 0) == []


def test_ambiguous_or_distant_fixes_are_unusable():
    path = SegmentPath([point(0, 0), point(0, 200), point(20, 200), point(20, 0)])
    assert path.project(*point(10, 70)) is None
    assert path.project(*point(-46, 70)) is None
    assert path.project(*point(21, 70)) == pytest.approx(350)
