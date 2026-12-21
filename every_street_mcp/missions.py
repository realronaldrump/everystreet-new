"""Score actual car routes against the same interval matcher used for trip credit."""

import asyncio
from itertools import pairwise
from statistics import median

from beanie import PydanticObjectId
from shapely.geometry import LineString, Point

from core.coverage import get_area_segment_index
from core.exceptions import ExternalServiceException
from core.http.valhalla import ValhallaClient
from core.spatial import coerce_coordinate_pair, geodesic_distance_meters
from db.models import CoverageArea, CoverageDriveEvent, CoverageState, Street, Trip
from street_coverage.intervals import (
    coverage_union,
    covered_fraction,
    intersect_intervals,
    missing_intervals,
)

from .records import page, read_rows
from .windows import HISTORY


def waypoints(index, inventory, start, end, baseline):
    """Seed different corridors, then extend to nearby unfinished streets."""
    origin, dest = Point(index.to_meters(*start)), Point(index.to_meters(*end))
    corridor = (
        LineString([index.to_meters(*p) for p in baseline]) if baseline else origin
    )
    options = []
    for street, geom in zip(index.segments, index.segment_geoms_meters, strict=True):
        s = inventory.get(street.segment_id)
        if not s:
            continue
        gaps = missing_intervals(s["intervals"])
        if not gaps:
            continue
        a, b = max(gaps, key=lambda gap: gap[1] - gap[0])
        center = geom.interpolate((a + b) / 2, normalized=True)
        length = (b - a) * geom.length
        score = length / (100 + center.distance(corridor))
        options.append((score, street.segment_id, center, length))
    options.sort(key=lambda v: (-v[0], v[1]))
    seeds = []
    paths = []
    for _, sid, center, _ in options:
        if seeds and min(center.distance(p) for p in seeds) < 150:
            continue
        seeds.append(center)
        chain = [center]
        remaining = [item for item in options[:150] if item[1] != sid]
        while remaining and len(chain) < 8:
            item = min(
                remaining,
                key=lambda v: (chain[-1].distance(v[2]) + 0.2 * v[2].distance(dest))
                / (50 + min(300, v[3])),
            )
            chain.append(item[2])
            remaining.remove(item)
        for size in sorted({1, min(4, len(chain)), len(chain)}):
            stops = chain[:size]
            if origin.distance(stops[-1]) + dest.distance(stops[0]) < origin.distance(
                stops[0]
            ) + dest.distance(stops[-1]):
                stops.reverse()
            paths.append([start, *[list(index.to_wgs84(p.x, p.y)) for p in stops], end])
        if len(seeds) == 4:
            break
    return paths


def score_route(result, index, inventory, speed):
    coords = (result.get("geometry") or {}).get("coordinates")
    miles = result["distance_meters"] / 1609.344
    minutes = result["duration_seconds"] / 60
    if not coords or len(coords) < 2 or not miles or not minutes:
        return None
    if len(coords) > 15000:
        raise ValueError("Choose a shorter route")
    matches = index.find_coverage_intervals(LineString(coords))
    # Count exact repeated edges once for each additional pass. Matched
    # intervals below are unique, so they add only the first pass on old roads.
    seen = set()
    repeat = 0.0
    for a, b in pairwise(coords):
        edge = tuple(sorted((tuple(a), tuple(b))))
        if edge in seen:
            repeat += geodesic_distance_meters(*a, *b) / 1609.344
        seen.add(edge)
    gains = {}
    for sid, evidence in matches.items():
        street = inventory.get(sid)
        if not street:
            continue
        repeat += street["length_miles"] * covered_fraction(
            intersect_intervals(evidence["intervals"], street["intervals"])
        )
        baseline = street["intervals"]
        projected = coverage_union(
            [*baseline, *evidence["intervals"]], street["length_miles"]
        )
        length = (covered_fraction(projected) - covered_fraction(baseline)) * street[
            "length_miles"
        ]
        if length > 0:
            gains[sid] = length
    new_miles = min(miles, sum(gains.values()))
    repeat = min(miles - new_miles, repeat)
    # Blend observed area-trip pace with route-specific Valhalla time. Do
    # not let faster historical travel erase the router's turn penalties.
    estimate = minutes
    if speed:
        estimate = max(minutes, 0.75 * minutes + 0.25 * 60 * miles / speed)
    return {
        "estimated_duration_minutes": estimate,
        "router_minutes": minutes,
        "estimated_total_miles": miles,
        "new_miles": new_miles,
        "target_miles": new_miles,
        "repeated_miles": repeat,
        "outside_or_unmatched_miles": miles - new_miles - repeat,
        "segment_ids": sorted(gains),
        "segment_count": len(gains),
        "street_names": sorted(
            {inventory[s]["street_name"] for s in gains if inventory[s]["street_name"]}
        ),
        "efficiency_score": new_miles / miles,
    }


async def missions(
    area_id,
    preferred_minutes,
    start_lat,
    start_lon,
    end_lat,
    end_lon,
    max_additional_minutes,
    route_index,
    offset,
    limit,
):
    oid = PydanticObjectId(area_id)
    area = await CoverageArea.get(oid)
    if area is None:
        raise ValueError("Area not found")
    if not 1 <= preferred_minutes <= 480 or (
        max_additional_minutes is not None and not 0 <= max_additional_minutes <= 480
    ):
        raise ValueError(
            "Use a total budget of 1 to 480 minutes and a nonnegative detour budget up to 480"
        )
    if start_lat is None and start_lon is None and len(area.bounding_box or []) == 4:
        west, south, east, north = area.bounding_box
        start_lat, start_lon = (north + south) / 2, (west + east) / 2
    start = coerce_coordinate_pair([start_lon, start_lat])
    end = (
        start
        if end_lat is None and end_lon is None
        else coerce_coordinate_pair([end_lon, end_lat])
    )
    if not start or not end:
        raise ValueError("Supply both valid coordinates for each endpoint")
    base = {"area_id": oid, "area_version": area.area_version}
    states = {
        s["segment_id"]: s
        for s in await read_rows(
            CoverageState,
            {"area_id": oid},
            {"segment_id": 1, "status": 1, "intervals": 1},
        )
    }
    streets = await read_rows(
        Street, base, {"segment_id": 1, "street_name": 1, "length_miles": 1}
    )
    inventory = {}
    for s in streets:
        sid = s["segment_id"]
        state = states.get(sid, {})
        if state.get("status") != "undriveable":
            inventory[sid] = {
                "street_name": s.get("street_name"),
                "length_miles": s["length_miles"],
                "intervals": [[0, 1]]
                if state.get("status") == "driven"
                else state.get("intervals") or [],
            }
    recent = (
        await CoverageDriveEvent.get_pymongo_collection()
        .find(base, {"trip_id": 1})
        .sort("driven_at", -1)
        .limit(200)
        .to_list(None)
    )
    speeds = await read_rows(
        Trip,
        {
            **HISTORY,
            "_id": {"$in": [r["trip_id"] for r in recent]},
            "avgSpeed": {"$gt": 0, "$lt": 100},
        },
        {"avgSpeed": 1},
    )
    speed = median(r["avgSpeed"] for r in speeds) if speeds else None
    index = await get_area_segment_index(oid, area.area_version)
    router = ValhallaClient()
    direct_coords = None
    baseline = {
        "estimated_duration_minutes": 0,
        "estimated_total_miles": 0,
        "new_miles": 0,
    }
    results = []
    if start != end:
        direct = await router.route([start, end], timeout_s=5)
        baseline = await asyncio.to_thread(score_route, direct, index, inventory, speed)
        if not baseline:
            raise ValueError("Unable to route the direct drive")
        direct_coords = direct["geometry"]["coordinates"]
        if baseline["new_miles"] > 0:
            results.append((baseline.copy(), [start, end], direct))
    paths = await asyncio.to_thread(
        waypoints, index, inventory, start, end, direct_coords
    )

    async def candidate(path):
        try:
            async with asyncio.timeout(6):
                route = await router.route(path, timeout_s=4)
        except (TimeoutError, ExternalServiceException):
            return None
        score = await asyncio.to_thread(score_route, route, index, inventory, speed)
        return (score, path, route) if score else None

    failures = 0
    for i in range(0, len(paths), 3):
        batch = await asyncio.gather(*(candidate(path) for path in paths[i : i + 3]))
        failures += batch.count(None)
        results.extend(row for row in batch if row)
    choices = []
    seen = set()
    results.sort(key=lambda r: (-r[0]["new_miles"], r[0]["estimated_duration_minutes"]))
    for score, path, route in results:
        duration = score["estimated_duration_minutes"]
        extra = max(0, duration - baseline["estimated_duration_minutes"])
        ids = tuple(score["segment_ids"])
        if (
            not ids
            or len(ids) > 500
            or ids in seen
            or duration > preferred_minutes
            or (max_additional_minutes is not None and extra > max_additional_minutes)
        ):
            continue
        seen.add(ids)
        gain = (
            100 * score["new_miles"] / area.driveable_length_miles
            if area.driveable_length_miles
            else 0
        )
        score.update(
            additional_minutes=extra,
            extra_new_miles_vs_direct=score["new_miles"] - baseline["new_miles"],
            predicted_coverage_gain=gain,
            predicted_coverage_after=min(100, area.coverage_percentage + gain),
            waypoints=path,
            route_index=len(choices),
            within_requested_duration=True,
        )
        choices.append((score, route))
        if len(choices) == 5:
            break
    payload = {
        "area_id": area_id,
        "area_version": area.area_version,
        "journal_revision": area.journal_revision,
        "requested_minutes": preferred_minutes,
        "max_additional_minutes": max_additional_minutes,
        "start_location": {"latitude": start_lat, "longitude": start_lon},
        "end_location": {"longitude": end[0], "latitude": end[1]},
        "direct": {
            key: baseline[key]
            for key in (
                "estimated_duration_minutes",
                "estimated_total_miles",
                "new_miles",
            )
        },
        "historical_median_mph": speed,
        "speed_sample_trips": len(speeds),
        "routes_attempted": len(paths),
        "routing_failures": failures,
        "method": "Valhalla auto routes with turns, one-ways and return travel. Time is at least router time, blending 25% historical area pace when available. Predicted new miles use uncovered intervals. Repeat mileage covers matched existing streets and exact retraced edges. Unassigned distance may be outside the area. Bounded search, no guarantee of optimality.",
        "coordinate_order": ["longitude", "latitude"],
        "recommendations": [s for s, _ in choices],
    }
    if route_index is not None:
        if not 0 <= route_index < len(choices):
            raise ValueError(
                "Select a returned route_index using the same planning inputs"
            )
        score, route = choices[route_index]
        steps = [
            m.get("instruction")
            for leg in route["raw"]["trip"]["legs"]
            for m in leg.get("maneuvers", [])
        ]
        payload["navigation"] = {
            "route_index": route_index,
            "track": page(route["geometry"]["coordinates"], offset, limit, 250),
            "directions": page(steps, offset, limit, 250),
        }
    return payload
