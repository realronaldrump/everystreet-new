"""Model-visible, lossless pages of historical trip geometry and observations."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from core.date_utils import parse_timestamp
from core.serialization import serialize_utc_datetime
from core.spatial import GeometryService, coerce_coordinate_pair
from trips.serialization import TripSerializer


class TripProximity(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_meters: float = Field(default=500, gt=0, le=100000)
    target: Literal["route", "start", "end"] = "route"

    def near_stage(self, query: dict) -> dict:
        keys = {"route": "gps", "start": "startGeoPoint", "end": "destinationGeoPoint"}
        return {
            "$geoNear": {
                "key": keys[self.target],
                "near": {
                    "type": "Point",
                    "coordinates": [self.longitude, self.latitude],
                },
                "maxDistance": self.radius_meters,
                "distanceField": "distance_to_query_meters",
                "spherical": True,
                "query": query,
            }
        }


TrackSource = Literal["raw", "matched", "display", "samples"]
TRACK_FIELDS = {
    "raw": "gps",
    "matched": "matchedGps",
    "display": "displayGps",
    "samples": "coordinates",
}
SUMMARY_FIELDS = {
    "transaction_id": "transactionId",
    "distance_miles": "distance",
    "average_speed_mph": "avgSpeed",
    "maximum_speed_mph": "maxSpeed",
    "fuel_gallons": "fuelConsumed",
    "idle_seconds": "totalIdleDuration",
    "start_place_id": "startPlaceId",
    "destination_place_id": "destinationPlaceId",
    "validation_status": "validation_status",
    "source": "source",
}
SUMMARY_PROJECTION = dict.fromkeys(
    [
        *SUMMARY_FIELDS.values(),
        "startTime",
        "endTime",
        "recurringRouteId",
        "imei",
        "startPlaceName",
        "destinationPlaceName",
        "startLocation",
        "destination",
    ],
    1,
)
DETAIL_FIELDS = {
    "status": "status",
    "start_time_zone": "startTimeZone",
    "end_time_zone": "endTimeZone",
    "start_odometer_miles": "startOdometer",
    "end_odometer_miles": "endOdometer",
    "hard_braking_count": "hardBrakingCounts",
    "hard_acceleration_count": "hardAccelerationCounts",
    "points_recorded": "pointsRecorded",
    "start_location": "startLocation",
    "destination_location": "destination",
    "start_place_id": "startPlaceId",
    "destination_place_id": "destinationPlaceId",
    "match_status": "matchStatus",
    "match_provider": "matchProvider",
    "match_confidence": "matchConfidence",
    "match_fallback_used": "matchFallbackUsed",
    "display_status": "displayGpsStatus",
    "coverage_status": "coverage_status",
    "inactive": "inactive",
    "invalid": "invalid",
}
DETAIL_PROJECTION = {
    **SUMMARY_PROJECTION,
    **dict.fromkeys(DETAIL_FIELDS.values(), 1),
    **dict.fromkeys(TRACK_FIELDS.values(), 1),
    "startGeoPoint": 1,
    "destinationGeoPoint": 1,
}


def _timestamp(value: Any) -> str | None:
    return serialize_utc_datetime(parse_timestamp(value)) if value else None


def endpoint_label(row, names, *, start=False):
    prefix = "start" if start else "destination"
    location = row.get("startLocation" if start else "destination")
    candidates = [
        names.get(str(row.get(prefix + "PlaceId"))),
        row.get(prefix + "PlaceName"),
    ]
    if isinstance(location, dict):
        candidates.extend(
            location.get(field)
            for field in ("name", "formatted_address", "formattedAddress", "address")
        )
    else:
        candidates.append(location)
    return next(
        (
            s.strip()
            for s in candidates
            if isinstance(s, str) and s.strip().casefold() not in {"", "n/a", "unknown"}
        ),
        None,
    )


def trip_summary(row: dict[str, Any], names=None, vehicles=None) -> dict[str, Any]:
    route_id = row.get("recurringRouteId")
    return {
        **{label: row.get(field) for label, field in SUMMARY_FIELDS.items()},
        "id": str(row["_id"]),
        "vehicle_id": (vehicles or {}).get(row.get("imei")),
        "origin_name": endpoint_label(row, names or {}, start=True),
        "destination_name": endpoint_label(row, names or {}),
        **(
            {"distance_to_query_meters": row["distance_to_query_meters"]}
            if "distance_to_query_meters" in row
            else {}
        ),
        "start_time": _timestamp(row.get("startTime")),
        "end_time": _timestamp(row.get("endTime")),
        "recurring_route_id": str(route_id) if route_id else None,
    }


def _geometry(value: Any) -> dict | None:
    if isinstance(value, list):
        return GeometryService.geometry_from_coordinate_pairs(value, allow_point=True)
    return GeometryService.parse_geojson(value)


def _parts(value: Any) -> list[list]:
    """Keep stored vertex order, duplicates and disjoint segment boundaries."""
    if not isinstance(value, dict):
        return []
    coords = value.get("coordinates")
    if not isinstance(coords, list) or not coords:
        return []
    match value.get("type"):
        case "Point":
            return [[coords]]
        case "LineString":
            return [coords]
        case "MultiLineString":
            return coords
        case _:
            return []


def trip_sample(point: dict[str, Any]) -> dict[str, Any]:
    pair = coerce_coordinate_pair(point)
    return {
        "latitude": pair[1] if pair else None,
        "longitude": pair[0] if pair else None,
        "timestamp": _timestamp(point.get("timestamp")),
        "speed_mph": point.get("speed"),
        **(
            {"heading_degrees": point["heading"]}
            if point.get("heading") is not None
            else {}
        ),
        **{
            key: point[key]
            for key in ("elevation", "altitude")
            if point.get(key) is not None
        },
    }


def _page(total: int, offset: int, limit: int) -> dict[str, Any]:
    if offset < 0 or not 1 <= limit <= 250:
        raise ValueError("Use a nonnegative offset and a limit from 1 to 250")
    returned = max(0, min(limit, total - offset))
    return {
        "offset": offset,
        "returned": returned,
        "total": total,
        "next_offset": offset + returned if offset + returned < total else None,
    }


def sample_page(samples: list, offset: int, limit: int) -> dict[str, Any]:
    return {
        **_page(len(samples), offset, limit),
        "samples": [trip_sample(point) for point in samples[offset : offset + limit]],
    }


def _geometry_page(
    geometry: dict | None, parts: list[list], offset: int, limit: int
) -> dict:
    page = _page(sum(map(len, parts)), offset, limit)
    segments = []
    start = 0
    for index, part in enumerate(parts):
        stop = start + len(part)
        if start < offset + limit and stop > offset:
            first = max(0, offset - start)
            segments.append(
                {
                    "segment_index": index,
                    "offset_in_segment": first,
                    "coordinates": part[first : offset + limit - start],
                }
            )
        start = stop
    return {
        **page,
        "geometry_type": geometry.get("type") if geometry else None,
        "coordinate_order": ["longitude", "latitude"],
        "segments": segments,
    }


def trip_details(
    row: dict, source: TrackSource, offset: int, limit: int, names=None, vehicles=None
) -> dict:
    samples = row.get("coordinates") or []
    geometry = {
        name: _geometry(row.get(field))
        for name, field in TRACK_FIELDS.items()
        if name != "samples"
    }
    parts = {name: _parts(value) for name, value in geometry.items()}
    raw_parts = parts["raw"]
    first = next((part[0] for part in raw_parts if part), None)
    last = next((part[-1] for part in reversed(raw_parts) if part), None)
    start = (
        (row.get("startGeoPoint") or {}).get("coordinates")
        or first
        or (coerce_coordinate_pair(samples[0]) if samples else None)
    )
    end = (
        (row.get("destinationGeoPoint") or {}).get("coordinates")
        or last
        or (coerce_coordinate_pair(samples[-1]) if samples else None)
    )
    track = (
        sample_page(samples, offset, limit)
        if source == "samples"
        else _geometry_page(geometry[source], parts[source], offset, limit)
    )
    return {
        "trip": {
            **trip_summary(row, names, vehicles),
            **{label: row.get(field) for label, field in DETAIL_FIELDS.items()},
            "duration_seconds": TripSerializer.calculate_duration_seconds(row),
            "start_point": {"type": "Point", "coordinates": start} if start else None,
            "end_point": {"type": "Point", "coordinates": end} if end else None,
        },
        "observations": {
            "available": bool(samples),
            "source": "stored measurements"
            if samples
            else "no timestamped observations stored",
            "fields": sorted(
                {
                    key
                    for point in samples
                    for key in (
                        "timestamp",
                        "speed",
                        "heading",
                        "elevation",
                        "altitude",
                    )
                    if point.get(key) is not None
                }
            ),
        },
        "point_counts": {
            **{name: sum(map(len, lines)) for name, lines in parts.items()},
            "samples": len(samples),
        },
        "track": {"source": source, **track},
    }
