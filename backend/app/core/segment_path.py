"""Direction-specific paths between consecutive named stops in ETTU full_path."""

import math
from itertools import groupby, pairwise
from operator import itemgetter

from app.core.stop_detector import _LAT_M, _LON_M, _gps_dist_m


class SegmentPath:
    MAX_OFFSET_M = 45.0

    def __init__(self, points: list[tuple[float, float]]):
        self._vertices = [(0.0, *points[0])]
        self.length_m = 0.0
        for a, b in pairwise(points):
            if a != b:
                self.length_m += _gps_dist_m(*a, *b)
                self._vertices.append((self.length_m, *b))

    def project(self, lat: float, lon: float) -> float | None:
        """Return metres along the path for a nearby, unambiguous GPS fix."""
        candidates = []
        for (start, a_lat, a_lon), (end, b_lat, b_lon) in pairwise(self._vertices):
            dx, dy = (b_lon - a_lon) * _LON_M, (b_lat - a_lat) * _LAT_M
            px, py = (lon - a_lon) * _LON_M, (lat - a_lat) * _LAT_M
            t = max(0.0, min(1.0, (px * dx + py * dy) / (end - start) ** 2))
            offset = math.hypot(px - t * dx, py - t * dy)
            if offset <= self.MAX_OFFSET_M:
                candidates.append((offset, start + t * (end - start)))

        if not candidates:
            return None
        error, along = min(candidates)
        # A crossing or hairpin can place two distant parts of a run within GPS noise.
        if any(dist <= error + 8 and abs(pos - along) > 60 for dist, pos in candidates):
            return None
        return along

    def ahead(self, start_m: float, distance_m: float) -> list[tuple[float, float, float]]:
        """Return (metres from start, lat, lon) at each bend and at the clipped end."""
        if not math.isfinite(start_m) or not math.isfinite(distance_m):
            return []
        start_m = max(0.0, start_m)
        target = min(self.length_m, start_m + distance_m)
        if target <= start_m:
            return []
        result = []
        # Avoid duplicate vertices when metre conversion rounds at a bend.
        epsilon = 1e-6
        for (start, a_lat, a_lon), (end, b_lat, b_lon) in pairwise(self._vertices):
            if end <= start_m + epsilon:
                continue
            if end >= target - epsilon:
                t = min(1.0, (target - start) / (end - start))
                result.append((target - start_m,
                               a_lat + t * (b_lat - a_lat),
                               a_lon + t * (b_lon - a_lon)))
                break
            result.append((end - start_m, b_lat, b_lon))
        return result


def build_segment_paths(stops: list[dict]) -> dict[tuple[int, int], SegmentPath]:
    """Key paths by direction and named stop index, preserving repeated stop IDs."""
    paths = {}
    ordered = sorted(stops, key=itemgetter("direction", "order"))
    for direction, entries in groupby(ordered, key=itemgetter("direction")):
        sequence = list(entries)
        named = [i for i, stop in enumerate(sequence) if stop["name"]]
        for index, (first, last) in enumerate(pairwise(named)):
            run = sequence[first:last + 1]
            # Unresolved IDs are removed during catalog loading, leaving order gaps.
            if any(b["order"] != a["order"] + 1 for a, b in pairwise(run)):
                continue
            points = [(p["lat"], p["lon"]) for p in run]
            if not all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in points):
                continue
            path = SegmentPath(points)
            if path.length_m > 0:
                paths[direction, index] = path
    return paths
