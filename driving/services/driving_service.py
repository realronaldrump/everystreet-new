import logging
import math
from collections import defaultdict
from itertools import pairwise
from typing import Any

from beanie import PydanticObjectId
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from core.casting import safe_float
from core.constants import MILES_TO_METERS
from core.mapping.factory import get_router
from core.spatial import (
    GeometryService,
    coerce_coordinate_pair,
    extract_line_sequences,
    geodesic_distance_meters,
)
from core.trip_query_spec import apply_trip_record_filters
from core.trip_source_policy import enforce_bouncie_source
from db.models import CoverageArea, CoverageState, Street, Trip
from street_coverage.intervals import missing_intervals
from tracking.services.tracking_service import TrackingService

logger = logging.getLogger(__name__)

CLUSTER_DISTANCE_M = 120.0


class DrivingNavigationRequest(BaseModel):
    area_id: PydanticObjectId
    current_position: dict[str, Any] | None = None
    segment_id: str | None = None

    model_config = ConfigDict(extra="forbid")


def sanitize_for_json(obj: Any) -> Any:
    """Recursively replaces NaN and Infinite floats with None for JSON compliance."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_for_json(v) for v in obj]
    return obj


def _normalize_location_source(source: str | None) -> str:
    if source == "current-position":
        return "client-provided"
    return source or "unknown"


async def _resolve_coverage_area(
    area_id: PydanticObjectId,
) -> CoverageArea:
    area = await CoverageArea.get(area_id)
    if not area:
        raise HTTPException(status_code=404, detail="Coverage area not found.")

    return area


def _segment_midpoint_coords(
    geometry: dict[str, Any] | None,
    intervals=(),
) -> tuple[float, float] | None:
    """Target the middle of the longest unfinished stretch, in physical distance."""
    sequences = extract_line_sequences(geometry, include_point=True)
    coords = sequences[0] if sequences else []
    if not coords:
        return None

    if len(coords) == 1:
        pair = coerce_coordinate_pair(coords[0])
        if not pair:
            return None
        return pair[0], pair[1]

    gaps = missing_intervals(intervals)
    if not gaps:
        return None
    start, end = max(gaps, key=lambda pair: pair[1] - pair[0])
    lengths = [geodesic_distance_meters(*a, *b) for a, b in pairwise(coords)]
    remaining = math.fsum(lengths) * (start + end) / 2
    for (a, b), length in zip(pairwise(coords), lengths, strict=True):
        if length > 0 and remaining <= length:
            fraction = remaining / length
            return (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
        remaining -= length
    return None


def _estimate_linestring_length_m(geometry: dict[str, Any] | None) -> float:
    sequences = extract_line_sequences(geometry, include_point=True)
    coords = sequences[0] if sequences else []
    if len(coords) < 2:
        return 0.0

    length_m = 0.0
    prev = coerce_coordinate_pair(coords[0])
    for coord in coords[1:]:
        cur = coerce_coordinate_pair(coord)
        if not prev or not cur:
            prev = cur
            continue
        length_m += GeometryService.haversine_distance(
            prev[0],
            prev[1],
            cur[0],
            cur[1],
            unit="meters",
        )
        prev = cur
    return length_m


async def _load_undriven_segments(area: CoverageArea) -> list[dict[str, Any]]:
    covered_miles = {}
    intervals = {}
    driven_segment_ids = set()
    undriveable_segment_ids = set()
    # CoverageState may omit explicit "undriven" rows; only fetch the
    # non-default statuses to avoid scanning an entire area worth of segments.
    async for state in CoverageState.find(
        {
            "area_id": area.id,
            "$or": [{"covered_length_miles": {"$gt": 0}}, {"status": "undriveable"}],
        },
    ):
        covered_miles[state.segment_id] = state.covered_length_miles
        intervals[state.segment_id] = state.intervals
        if state.status == "driven":
            driven_segment_ids.add(state.segment_id)
        elif state.status == "undriveable":
            undriveable_segment_ids.add(state.segment_id)

    segments = []
    async for street in Street.find(
        Street.area_id == area.id,
        Street.area_version == area.area_version,
    ):
        if street.segment_id in driven_segment_ids:
            continue
        if street.segment_id in undriveable_segment_ids:
            continue

        midpoint = _segment_midpoint_coords(
            street.geometry, intervals.get(street.segment_id, [])
        )
        if midpoint is None:
            continue
        segments.append(
            {
                "midpoint": midpoint,
                "segment_id": street.segment_id,
                "street_name": street.street_name,
                "geometry": street.geometry or {},
                "length_m": max(
                    0.0,
                    safe_float(street.length_miles)
                    - covered_miles.get(street.segment_id, 0.0),
                )
                * MILES_TO_METERS,
            },
        )

    return segments


def _find_nearest_segment(
    segments: list[dict[str, Any]],
    current_lon: float,
    current_lat: float,
) -> tuple[dict[str, Any] | None, tuple[float, float] | None]:
    best_segment = None
    best_midpoint = None
    best_distance = None

    for segment in segments:
        midpoint = segment.get("midpoint")
        if not midpoint:
            continue

        distance = GeometryService.haversine_distance(
            current_lon,
            current_lat,
            midpoint[0],
            midpoint[1],
            unit="meters",
        )

        if best_distance is None or distance < best_distance:
            best_distance = distance
            best_segment = segment
            best_midpoint = midpoint

    return best_segment, best_midpoint


def _cluster_segments(
    segments: list[dict[str, Any]],
    current_lon: float,
    current_lat: float,
    *,
    threshold_m: float,
    min_cluster_size: int,
) -> list[dict[str, Any]]:
    if not segments:
        return []

    # The grid is a broad phase for the same great-circle distance used below.
    # Its cell width depends on the streets, even when starting in another state.
    lat_deg = math.degrees(threshold_m / GeometryService.EARTH_RADIUS_M)
    max_lat = max(
        (abs(s["midpoint"][1]) for s in segments if s.get("midpoint")), default=0
    )
    lon_scale = math.cos(math.radians(min(90, max_lat + lat_deg)))
    lon_deg = lat_deg / max(1e-8, lon_scale)

    if lat_deg <= 0 or lon_deg <= 0:
        return []

    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, segment in enumerate(segments):
        midpoint = segment.get("midpoint")
        if not midpoint:
            continue
        lon, lat = midpoint
        cell = (int(lon / lon_deg), int(lat / lat_deg))
        grid[cell].append(idx)

    parent = list(range(len(segments)))

    def find_root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        root_i = find_root(i)
        root_j = find_root(j)
        if root_i != root_j:
            parent[root_j] = root_i

    for idx, segment in enumerate(segments):
        midpoint = segment.get("midpoint")
        if not midpoint:
            continue
        lon, lat = midpoint
        cell = (int(lon / lon_deg), int(lat / lat_deg))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other_idx in grid.get((cell[0] + dx, cell[1] + dy), []):
                    if other_idx <= idx:
                        continue
                    other_midpoint = segments[other_idx].get("midpoint")
                    if not other_midpoint:
                        continue
                    distance = GeometryService.haversine_distance(
                        lon,
                        lat,
                        other_midpoint[0],
                        other_midpoint[1],
                        unit="meters",
                    )
                    if distance <= threshold_m:
                        union(idx, other_idx)

    groups: dict[int, list[int]] = defaultdict(list)
    for idx in range(len(segments)):
        groups[find_root(idx)].append(idx)

    clusters = []
    for indices in groups.values():
        if len(indices) < min_cluster_size:
            continue

        cluster_segments = []
        total_length_m = 0.0
        centroid_lon = 0.0
        centroid_lat = 0.0
        nearest_segment = None
        nearest_distance = None

        for idx in indices:
            segment = segments[idx]
            midpoint = segment.get("midpoint")
            if not midpoint:
                continue

            centroid_lon += midpoint[0]
            centroid_lat += midpoint[1]

            length_m = segment.get("length_m") or 0.0
            if length_m <= 0:
                length_m = _estimate_linestring_length_m(segment.get("geometry"))
            total_length_m += length_m

            distance = GeometryService.haversine_distance(
                current_lon,
                current_lat,
                midpoint[0],
                midpoint[1],
                unit="meters",
            )
            if nearest_distance is None or distance < nearest_distance:
                nearest_distance = distance
                nearest_segment = segment

            cluster_segments.append(
                {
                    "segment_id": segment.get("segment_id"),
                    "street_name": segment.get("street_name"),
                    "geometry": segment.get("geometry"),
                    "length_m": length_m,
                },
            )

        if not cluster_segments:
            continue

        centroid_lon /= len(cluster_segments)
        centroid_lat /= len(cluster_segments)

        distance_to_cluster_m = GeometryService.haversine_distance(
            current_lon,
            current_lat,
            centroid_lon,
            centroid_lat,
            unit="meters",
        )

        efficiency_score = total_length_m / max(distance_to_cluster_m, 1.0)

        clusters.append(
            {
                "cluster_id": len(clusters),
                "segment_count": len(cluster_segments),
                "segments": cluster_segments,
                "centroid": [centroid_lon, centroid_lat],
                "total_length_m": total_length_m,
                "distance_to_cluster_m": distance_to_cluster_m,
                "efficiency_score": efficiency_score,
                "nearest_segment": {
                    "segment_id": (
                        nearest_segment.get("segment_id") if nearest_segment else None
                    ),
                    "street_name": (
                        nearest_segment.get("street_name") if nearest_segment else None
                    ),
                    "geometry": (
                        nearest_segment.get("geometry") if nearest_segment else None
                    ),
                },
            },
        )

    return clusters


async def _get_route(
    start_lon: float,
    start_lat: float,
    end_lon: float,
    end_lat: float,
) -> dict[str, Any]:
    """Calls active mapping router to get a route between two points."""
    client = await get_router()
    try:
        result = await client.route(
            [(start_lon, start_lat), (end_lon, end_lat)],
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    geometry = result.get("geometry")
    if not geometry:
        raise HTTPException(
            status_code=404,
            detail="No route found by active routing API.",
        )

    return {
        "geometry": geometry,
        "duration": result.get("duration_seconds", 0),
        "distance": result.get("distance_meters", 0),
    }


def _extract_position_from_gps_data(gps_data: dict) -> tuple[float, float, str] | None:
    """Extracts (lat, lon, source) from trip GPS data."""
    if not gps_data or not gps_data.get("coordinates"):
        return None

    coords = gps_data["coordinates"]
    geom_type = gps_data.get("type")

    if geom_type == "LineString":
        if coords:
            lon, lat = coords[-1]
            return lat, lon, "last-trip-end"

    elif geom_type == "MultiLineString":
        if coords and len(coords) > 0:
            last_segment = coords[-1]
            if last_segment and len(last_segment) >= 2:
                lon, lat = last_segment[-1]
                return lat, lon, "last-trip-end-multi"

    elif geom_type == "Point":
        lon, lat = coords
        return lat, lon, "last-trip-end-point"

    return None


async def get_current_position(
    current_position: dict[str, Any] | None,
) -> tuple[float, float, str]:
    """Determines the current position from request, live tracking, or last trip."""
    if current_position and "lat" in current_position and "lon" in current_position:
        return (
            float(current_position["lat"]),
            float(current_position["lon"]),
            "current-position",
        )

    try:
        active_trip = await TrackingService.get_active_trip()
        if active_trip:
            position = _extract_position_from_gps_data(
                active_trip.get("gps", {}),
            )
            if position:
                return position
    except Exception:
        pass

    last_trip = (
        await Trip.find(
            enforce_bouncie_source(apply_trip_record_filters({})),
        )
        .sort("-endTime")
        .limit(1)
        .to_list()
    )
    if not last_trip:
        raise HTTPException(
            status_code=404,
            detail="No trip history available to determine current position.",
        )

    last_trip_doc = last_trip[0]
    gps_data = getattr(last_trip_doc, "gps", None)
    if not isinstance(gps_data, dict):
        gps_data = {}
    position = _extract_position_from_gps_data(gps_data)
    if position:
        return position

    raise HTTPException(
        status_code=404,
        detail="Could not determine current position from last trip history.",
    )


class DrivingService:
    """Driving navigation service helpers."""

    @staticmethod
    async def get_next_driving_navigation_route(
        payload: DrivingNavigationRequest,
    ) -> dict[str, Any]:
        """Find a route to the nearest undriven street (or a specific segment)."""
        area = await _resolve_coverage_area(payload.area_id)
        undriven_segments = await _load_undriven_segments(area)

        if not undriven_segments:
            return {
                "status": "completed",
                "message": f"All streets in {area.display_name} are driven.",
            }

        current_position = payload.current_position
        current_lon = None
        current_lat = None
        location_source = None

        if isinstance(current_position, dict):
            pair = coerce_coordinate_pair(
                [current_position.get("lon"), current_position.get("lat")],
            )
            if pair:
                current_lon, current_lat = pair
                location_source = "client-provided"

        if current_lon is None or current_lat is None:
            current_lat, current_lon, location_source = await get_current_position(
                payload.current_position,
            )

        location_source = _normalize_location_source(location_source)

        segment_id = payload.segment_id
        target_segment = None
        target_midpoint = None

        if segment_id:
            target_segment = next(
                (
                    segment
                    for segment in undriven_segments
                    if segment.get("segment_id") == segment_id
                ),
                None,
            )
            if not target_segment:
                raise HTTPException(
                    status_code=404,
                    detail="Requested segment not found or already driven.",
                )
            target_midpoint = target_segment["midpoint"]
            if not target_midpoint:
                raise HTTPException(
                    status_code=404,
                    detail="Target segment has no valid geometry.",
                )
        else:
            target_segment, target_midpoint = _find_nearest_segment(
                undriven_segments,
                current_lon,
                current_lat,
            )
            if not target_segment or not target_midpoint:
                raise HTTPException(
                    status_code=404,
                    detail="No routable undriven streets found.",
                )

        route = await _get_route(
            current_lon,
            current_lat,
            target_midpoint[0],
            target_midpoint[1],
        )

        response = {
            "status": "success",
            "route_geometry": route.get("geometry"),
            "route_duration_seconds": route.get("duration", 0),
            "route_distance_meters": route.get("distance", 0),
            "target_street": {
                "street_name": target_segment.get("street_name") or "Unnamed Street",
                "segment_id": target_segment.get("segment_id"),
            },
            "location_source": location_source,
        }

        return sanitize_for_json(response)

    @staticmethod
    async def suggest_next_street(
        area_id: PydanticObjectId,
        current_lat: float,
        current_lon: float,
        top_n: int = 3,
        min_cluster_size: int = 1,
    ) -> dict[str, Any]:
        """Suggest efficient clusters of undriven streets."""
        area = await CoverageArea.get(area_id)

        if not area:
            raise HTTPException(status_code=404, detail="Coverage area not found.")

        if not coerce_coordinate_pair([current_lon, current_lat]):
            raise HTTPException(status_code=400, detail="Invalid current position.")

        undriven_segments = await _load_undriven_segments(area)
        if not undriven_segments:
            return {
                "status": "no_streets",
                "message": f"No undriven streets found in {area.display_name}.",
            }

        top_n = max(top_n, 1)
        min_cluster_size = max(min_cluster_size, 1)

        clusters = _cluster_segments(
            undriven_segments,
            current_lon,
            current_lat,
            threshold_m=CLUSTER_DISTANCE_M,
            min_cluster_size=min_cluster_size,
        )

        if not clusters:
            return {
                "status": "no_clusters",
                "message": "No efficient clusters found.",
            }

        clusters.sort(
            key=lambda cluster: cluster.get("efficiency_score", 0),
            reverse=True,
        )
        return sanitize_for_json(
            {
                "status": "success",
                "suggested_clusters": clusters[:top_n],
            },
        )


__all__ = ["DrivingNavigationRequest", "DrivingService"]
