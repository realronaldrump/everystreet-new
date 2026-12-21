"""Match metric trace edges to traveled intervals on individual road legs.

The spatial index selects nearby roads. In the frame of one trace edge, a
road leg's signed offset and its distance along the road are both linear in
distance along the trace. Clip to flat ends and compare those functions only
where they overlap. This keeps results independent of vertex spacing and
avoids projecting a point onto a different arm of a loop or switchback.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

import numpy as np
import shapely
from shapely.geometry import LineString
from shapely.ops import substring

from street_coverage.intervals import continuity_tolerance, union_intervals

# The persisted interval schema is unchanged. A new algorithm revision invalidates
# cached trip matches without hiding published evidence while other areas refresh.
MATCHING_VERSION = "coverage-intervals-v3"
MATCH_ALGORITHM_REVISION = 5
MAX_LOCAL_ANGLE_DEGREES = 45
AMBIGUITY_METERS = 0.75
TRACE_BATCH_SIZE = 512
JUNCTION_REACH_METERS = 25.0
JUNCTION_EVIDENCE_METERS = 3.0
MIN_EVIDENCE_METERS = 1.0
EPSILON = 1e-8
COSINE_LIMIT = math.cos(math.radians(MAX_LOCAL_ANGLE_DEGREES))


@dataclass(slots=True)
class _Candidate:
    road: int
    start: float
    end: float
    offset: float
    slope: float
    position: float
    scale: float

    def at(self, t):
        return self.offset + self.slope * (t - self.start)

    def along_road(self, t):
        return self.position + self.scale * (t - self.start)


def _road_legs(street):
    distance = 0.0
    for a, b in pairwise(street.coords):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length:
            yield a[0], a[1], dx, dy, length, distance
            distance += length


def _candidates(road, legs, frame, tolerance):
    x, y, ux, uy, extent = frame
    for px, py, dx, dy, length, position in legs:
        along = dx * ux + dy * uy
        if abs(along) <= EPSILON or abs(along) < COSINE_LIMIT * length:
            continue
        t = (px - x) * ux + (py - y) * uy
        start = max(0.0, min(t, t + along))
        end = min(extent, max(t, t + along))
        if end - start <= EPSILON:
            continue
        offset = (py - y) * ux - (px - x) * uy
        slope = (dy * ux - dx * uy) / along
        if slope:
            left = (-tolerance - offset) / slope + t
            right = (tolerance - offset) / slope + t
            start = max(start, min(left, right))
            end = min(end, max(left, right))
            if end - start <= EPSILON:
                continue
        elif abs(offset) > tolerance:
            continue
        scale = length / along
        yield _Candidate(
            road,
            start,
            end,
            offset + slope * (start - t),
            slope,
            position + scale * (start - t),
            scale,
        )


def _winning_pieces(choices):
    """Split where abs(offset A) - abs(offset B) can cross the ambiguity band."""
    choices.sort(key=lambda row: row.start)
    cuts = {t for row in choices for t in (row.start, row.end)}
    for i, a in enumerate(choices):
        for j in range(i + 1, len(choices)):
            b = choices[j]
            if b.start >= a.end:
                break
            # |A| - |B| = +/- margin implies A +/- B = +/- margin.
            # Extra roots only subdivide an interval with the same winner.
            for sign in (-1, 1):
                slope = a.slope + sign * b.slope
                if slope == 0:
                    continue
                delta = a.at(b.start) + sign * b.offset
                for margin in (-AMBIGUITY_METERS, AMBIGUITY_METERS):
                    crossing = b.start + (margin - delta) / slope
                    if b.start < crossing < min(a.end, b.end):
                        cuts.add(crossing)
    active = []
    index = 0
    for start, end in pairwise(sorted(cuts)):
        while index < len(choices) and choices[index].start <= start:
            active.append(choices[index])
            index += 1
        active = [row for row in active if row.end > start]
        if not active or end - start <= EPSILON:
            continue
        middle = (start + end) / 2
        ranked = sorted(active, key=lambda row: abs(row.at(middle)))
        if len(ranked) > 1 and (
            abs(ranked[1].at(middle)) - abs(ranked[0].at(middle)) < AMBIGUITY_METERS
        ):
            continue
        yield ranked[0], start, end


def match_projected_intervals(
    segment_ids: list[str],
    geometries: list,
    tree,
    trace,
    tolerance: float,
    *,
    bounds=None,
) -> dict[str, dict[str, Any]]:
    if not geometries or trace.is_empty:
        return {}
    lines = list(trace.geoms) if trace.geom_type == "MultiLineString" else [trace]
    if bounds is not None:
        west, south, east, north = bounds
        west, south, east, north = (
            west - tolerance,
            south - tolerance,
            east + tolerance,
            north + tolerance,
        )
    legs = {}
    lengths = {}
    intervals = defaultdict(list)
    offsets = defaultdict(float)
    for line in lines:
        # Never use the end of one GPS fragment as junction evidence for another.
        local = defaultdict(list)
        edges = []
        frames = []
        starts = []
        distance = 0.0
        for a, b in pairwise(line.coords):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            distance += length
            if bounds is not None and (
                max(a[0], b[0]) < west
                or min(a[0], b[0]) > east
                or max(a[1], b[1]) < south
                or min(a[1], b[1]) > north
            ):
                continue
            if length > EPSILON:
                starts.append(distance - length)
                edges.append(LineString([a, b]))
                frames.append((a[0], a[1], dx / length, dy / length, length))
        for first in range(0, len(edges), TRACE_BATCH_SIZE):
            batch = np.asarray(edges[first : first + TRACE_BATCH_SIZE], dtype=object)
            buffers = shapely.buffer(batch, tolerance, cap_style="flat")
            pairs = tree.query(buffers, predicate="intersects")
            candidates = defaultdict(list)
            for edge_index, road_index in zip(*pairs, strict=True):
                road = int(road_index)
                if road not in legs:
                    legs[road] = list(_road_legs(geometries[road]))
                    lengths[road] = geometries[road].length
                candidates[edge_index].extend(
                    _candidates(road, legs[road], frames[first + edge_index], tolerance)
                )
            for index, choices in candidates.items():
                origin = starts[first + index]
                for best, start, end in _winning_pieces(choices):
                    road = best.road
                    # Keep the specific visit and direction that earned each
                    # endpoint. Projecting onto the entire trace picks the first
                    # occurrence even when the road was driven on a later pass.
                    a, b = (start, end) if best.scale > 0 else (end, start)
                    length = lengths[road]
                    local[road].append(
                        (
                            max(0.0, best.along_road(a) / length),
                            min(1.0, best.along_road(b) / length),
                            origin + a,
                            origin + b,
                        )
                    )
                    offsets[road] = max(
                        offsets[road], abs(best.at(start)), abs(best.at(end))
                    )

        for road, parts in local.items():
            street = geometries[road]
            intervals[road].extend(_extend_to_junctions(street, parts, line, tolerance))

    result = {}
    for road, parts in intervals.items():
        length = lengths[road]
        raw = union_intervals(parts)
        # Apply the graze test before snapping either endpoint to a junction.
        covered = math.fsum(end - start for start, end in raw) * length
        if covered < min(MIN_EVIDENCE_METERS, length / 2):
            continue
        result[segment_ids[road]] = {
            "intervals": union_intervals(raw, tolerance=continuity_tolerance(length)),
            "max_offset_meters": offsets[road],
        }
    return result


def _extend_to_junctions(street, parts, trace, tolerance):
    """Check only the approach or exit adjoining the evidence on this pass."""
    merged = union_intervals(part[:2] for part in parts)
    if not merged:
        return merged
    length = street.length
    for at_start in (True, False):
        start, end = merged[0] if at_start else merged[-1]
        position = start if at_start else end
        gap = (position if at_start else 1.0 - position) * length
        if (
            gap < continuity_tolerance(length) * length
            or gap > JUNCTION_REACH_METERS
            or (end - start) * length
            < max(gap, min(JUNCTION_EVIDENCE_METERS, length / 2))
        ):
            continue
        node = shapely.Point(street.coords[0] if at_start else street.coords[-1])
        for low, high, entry, exit_at in parts:
            if abs((low if at_start else high) - position) > 1e-9:
                continue
            anchor, interior = (entry, exit_at) if at_start else (exit_at, entry)
            direction = 1 if anchor > interior else -1
            limit = max(
                0.0, min(trace.length, anchor + direction * (gap + 2 * tolerance))
            )
            if abs(limit - anchor) <= EPSILON:
                continue
            approach = substring(trace, anchor, limit)
            if approach.distance(node) > tolerance or approach.project(node) <= EPSILON:
                continue
            if at_start:
                merged[0][0] = 0.0
            else:
                merged[-1][1] = 1.0
            break
    return merged
