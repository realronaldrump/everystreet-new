"""Bouncie payload normalization helpers."""

from __future__ import annotations

import contextlib
import logging
import math
from datetime import datetime
from typing import Any

from core.date_utils import parse_timestamp
from core.spatial import (
    GeometryService,
    coerce_coordinate_pair,
    sanitize_geojson_geometry,
)

logger = logging.getLogger(__name__)


def _decode_polyline5(encoded: str) -> list[list[float]]:
    """Decode a precision-5 encoded polyline into [lon, lat] coordinate pairs."""
    coords: list[list[float]] = []
    index = 0
    lat = 0
    lng = 0
    length = len(encoded or "")

    while index < length:
        shift = 0
        result = 0
        while True:
            if index >= length:
                raise ValueError("Invalid polyline encoding")
            byte = ord(encoded[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        lat += ~(result >> 1) if (result & 1) else (result >> 1)

        shift = 0
        result = 0
        while True:
            if index >= length:
                raise ValueError("Invalid polyline encoding")
            byte = ord(encoded[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        lng += ~(result >> 1) if (result & 1) else (result >> 1)

        coords.append([lng / 1e5, lat / 1e5])

    return coords


def _observation_metrics(entry, point, gps):
    for field in ("speed", "heading", "elevation", "altitude"):
        value = point.get(field)
        if value is None:
            value = gps.get(field)
        if value is not None:
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                number = float(value)
                if math.isfinite(number):
                    entry[field] = number


def normalize_webhook_trip_data_points(
    data_points: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize tripData points to canonical coordinate entries."""
    if not isinstance(data_points, list):
        return []
    normalized: list[dict[str, Any]] = []
    for point in data_points:
        if not isinstance(point, dict):
            continue
        timestamp = parse_timestamp(point.get("timestamp"))
        gps = point.get("gps") or {}
        if not isinstance(gps, dict):
            continue
        lat = gps.get("lat")
        lon = gps.get("lon")
        if timestamp is None or lat is None or lon is None:
            continue
        is_valid, pair = GeometryService.validate_coordinate_pair([lon, lat])
        if not is_valid or pair is None:
            continue
        entry: dict[str, Any] = {
            "timestamp": timestamp,
            "lat": pair[1],
            "lon": pair[0],
        }
        _observation_metrics(entry, point, gps)
        normalized.append(entry)
    return normalized


def normalize_existing_coordinates(
    coords: Any,
    *,
    validate_coords: bool = False,
) -> list[dict[str, Any]]:
    """Normalize stored coordinate entries with parsed timestamps."""
    if not isinstance(coords, list):
        return []

    normalized: list[dict[str, Any]] = []
    for item in coords:
        if not isinstance(item, dict):
            continue
        timestamp = item.get("timestamp")
        if isinstance(timestamp, str):
            timestamp = parse_timestamp(timestamp)
        if timestamp is None:
            continue

        lat = item.get("lat")
        lon = item.get("lon")
        if validate_coords:
            if lat is None or lon is None:
                continue
            is_valid, pair = GeometryService.validate_coordinate_pair([lon, lat])
            if not is_valid or pair is None:
                continue
            lat = pair[1]
            lon = pair[0]

        entry: dict[str, Any] = {
            "timestamp": timestamp,
            "lat": lat,
            "lon": lon,
        }
        _observation_metrics(entry, item, {})
        normalized.append(entry)

    return normalized


def normalize_webhook_trip_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    """Normalize webhook tripMetrics payload into canonical fields."""
    if not isinstance(metrics, dict):
        return {}

    normalized: dict[str, Any] = {}

    avg_speed = metrics.get("averageDriveSpeed")
    if avg_speed is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["avgSpeed"] = float(avg_speed)

    idling_time = metrics.get("totalIdlingTime")
    if idling_time is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["totalIdleDuration"] = float(idling_time)

    hard_braking = metrics.get("hardBrakingCounts")
    if hard_braking is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["hardBrakingCounts"] = int(hard_braking)

    hard_acceleration = metrics.get("hardAccelerationCounts")
    if hard_acceleration is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["hardAccelerationCounts"] = int(hard_acceleration)

    trip_distance = metrics.get("tripDistance")
    if trip_distance is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["distance"] = float(trip_distance)

    trip_time = metrics.get("tripTime")
    if trip_time is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["duration"] = float(trip_time)

    max_speed = metrics.get("maxSpeed")
    if max_speed is not None:
        with contextlib.suppress(TypeError, ValueError):
            normalized["maxSpeed"] = float(max_speed)

    metrics_timestamp = parse_timestamp(metrics.get("timestamp"))
    if metrics_timestamp:
        normalized["lastUpdate"] = metrics_timestamp

    return normalized


def _normalize_rest_gps(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None

    # Prefer GeoJSON parsing.
    geojson = GeometryService.parse_geojson(value)
    if geojson is not None:
        normalized = sanitize_geojson_geometry(geojson)
        if normalized is not None:
            return normalized
        logger.warning("Invalid gps GeoJSON from Bouncie REST payload")
        return None

    # If we received a list of coordinate pairs, try to build geometry.
    if isinstance(value, list):
        geometry = GeometryService.geometry_from_coordinate_pairs(value)
        if geometry is not None:
            return geometry

    if isinstance(value, str) and value.strip():
        try:
            coords = _decode_polyline5(value.strip())
        except ValueError:
            logger.warning("Invalid gps polyline from Bouncie REST payload")
            return None
        geometry = GeometryService.geometry_from_coordinate_pairs(coords)
        if geometry is not None:
            return geometry

    logger.warning("Unsupported gps format from Bouncie REST payload")
    return None


def rest_observations(trip: dict[str, Any]) -> list[dict[str, Any]]:
    """Only measured, timestamped records from this historical REST response."""
    gps = trip.get("gps")
    sources = [
        trip.get("coordinates"),
        trip.get("samples"),
        trip.get("tripData"),
        gps.get("coordinates") if isinstance(gps, dict) else gps,
    ]
    samples = {}
    for source in sources:
        if not isinstance(source, list):
            continue
        for point in source:
            if not isinstance(point, dict):
                continue
            position = point.get("gps") or point
            if not isinstance(position, dict):
                continue
            pair = coerce_coordinate_pair(position)
            timestamp = parse_timestamp(point.get("timestamp"))
            if pair is None or timestamp is None:
                continue
            entry = samples.setdefault(
                timestamp, {"timestamp": timestamp, "lon": pair[0], "lat": pair[1]}
            )
            _observation_metrics(entry, point, position)
    return [samples[key] for key in sorted(samples)]


def normalize_rest_trip_payload(trip: dict[str, Any]) -> dict[str, Any]:
    """Normalize REST /v1/trips payload into canonical trip fields."""
    normalized = dict(trip)

    start_time = normalized.get("startTime")
    if start_time is not None and not isinstance(start_time, datetime):
        normalized["startTime"] = parse_timestamp(start_time)
    end_time = normalized.get("endTime")
    if end_time is not None and not isinstance(end_time, datetime):
        normalized["endTime"] = parse_timestamp(end_time)

    time_zone = normalized.get("timeZone")
    for field in ("startTimeZone", "endTimeZone"):
        value = normalized.get(field) or time_zone
        if value:
            normalized[field] = "UTC" if value == "0000" else value
        else:
            normalized.pop(field, None)

    if "averageSpeed" in normalized:
        with contextlib.suppress(TypeError, ValueError):
            normalized["avgSpeed"] = float(normalized.get("averageSpeed"))
    if "hardBrakingCount" in normalized:
        with contextlib.suppress(TypeError, ValueError):
            normalized["hardBrakingCounts"] = int(normalized.get("hardBrakingCount"))
    if "hardAccelerationCount" in normalized:
        with contextlib.suppress(TypeError, ValueError):
            normalized["hardAccelerationCounts"] = int(
                normalized.get("hardAccelerationCount"),
            )
    if "totalIdlingTime" in normalized:
        with contextlib.suppress(TypeError, ValueError):
            normalized["totalIdleDuration"] = float(normalized.get("totalIdlingTime"))
    elif "totalIdleDuration" in normalized:
        with contextlib.suppress(TypeError, ValueError):
            normalized["totalIdleDuration"] = float(normalized.get("totalIdleDuration"))

    gps = normalized.get("gps")
    samples = rest_observations(trip)
    for field in ("coordinates", "samples", "tripData"):
        normalized.pop(field, None)
    if samples:
        normalized["coordinates"] = samples
    normalized["gps"] = _normalize_rest_gps(gps)
    if not normalized["gps"] and samples:
        normalized["gps"] = GeometryService.geometry_from_coordinate_dicts(samples)

    # Strip superseded keys to avoid propagating aliases.
    for key in (
        "averageSpeed",
        "hardBrakingCount",
        "hardAccelerationCount",
        "totalIdlingTime",
        "timeZone",
    ):
        normalized.pop(key, None)

    return normalized


__all__ = [
    "normalize_existing_coordinates",
    "normalize_rest_trip_payload",
    "normalize_webhook_trip_data_points",
    "normalize_webhook_trip_metrics",
]
