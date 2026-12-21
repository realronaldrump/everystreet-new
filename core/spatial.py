"""
Spatial and geometry utilities.

Centralizes GeoJSON handling, coordinate validation, distance
calculations, Shapely/pyproj helpers, and routing geometry utilities.
"""

from __future__ import annotations

import json
import logging
import math
from typing import TYPE_CHECKING, Any

import pyproj
from shapely.validation import make_valid

from core.constants import FEET_PER_METER, METERS_TO_MILES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from shapely.geometry.base import BaseGeometry

logger = logging.getLogger(__name__)

WGS84 = pyproj.CRS("EPSG:4326")
GEOD = pyproj.Geod(ellps="WGS84")


class GeometryService:
    """Authoritative geometry operations for the application."""

    EARTH_RADIUS_M = 6371000.0

    @staticmethod
    def validate_coordinate_pair(
        coord: Sequence[Any],
    ) -> tuple[bool, list[float] | None]:
        """Validate a [lon, lat] coordinate pair."""
        if not isinstance(coord, list | tuple) or len(coord) < 2:
            return False, None
        try:
            lon = float(coord[0])
            lat = float(coord[1])
        except (TypeError, ValueError, IndexError):
            return False, None
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            return False, None
        return True, [lon, lat]

    @staticmethod
    def haversine_distance(
        lon1: float,
        lat1: float,
        lon2: float,
        lat2: float,
        unit: str = "meters",
    ) -> float:
        """Calculate the great-circle distance using the Haversine formula."""
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        dphi = math.radians(lat2 - lat1)
        dlmb = math.radians(lon2 - lon1)
        a = (
            math.sin(dphi / 2) ** 2
            + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
        )
        distance_m = (
            2 * GeometryService.EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))
        )
        if unit == "meters":
            return distance_m
        if unit == "miles":
            return distance_m * METERS_TO_MILES
        if unit == "km":
            return distance_m / 1000.0
        msg = "Invalid unit. Use 'meters', 'miles', or 'km'."
        raise ValueError(msg)

    @staticmethod
    def parse_geojson(value: Any) -> dict[str, Any] | None:
        """Parse GeoJSON geometry from a dict or JSON string."""
        if value is None:
            return None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return None
        if isinstance(value, dict):
            if value.get("type") == "Feature":
                geometry = value.get("geometry")
                return geometry if isinstance(geometry, dict) else None
            if "type" in value:
                return value
        return None

    @staticmethod
    def geometry_from_coordinate_pairs(
        coords: Iterable[Sequence[Any]],
        *,
        allow_point: bool = True,
        dedupe: bool = False,
        validate: bool = True,
    ) -> dict[str, Any] | None:
        """Build a GeoJSON Point/LineString from coordinate pairs."""
        if not coords:
            return None

        cleaned: list[list[float]] = []
        for coord in coords:
            if validate:
                is_valid, pair = GeometryService.validate_coordinate_pair(coord)
                if not is_valid or pair is None:
                    continue
            else:
                try:
                    pair = [float(coord[0]), float(coord[1])]
                except (TypeError, ValueError, IndexError):
                    continue
            cleaned.append(pair)

        if not cleaned:
            return None

        if dedupe:
            unique: list[list[float]] = []
            for coord in cleaned:
                if not unique or coord != unique[-1]:
                    unique.append(coord)
            cleaned = unique

        if len(cleaned) == 1:
            return {"type": "Point", "coordinates": cleaned[0]} if allow_point else None
        if len(cleaned) < 2:
            return None
        return {"type": "LineString", "coordinates": cleaned}

    @staticmethod
    def geometry_from_coordinate_dicts(
        coords: Iterable[dict[str, Any]],
        *,
        lon_key: str = "lon",
        lat_key: str = "lat",
        allow_point: bool = True,
        dedupe: bool = True,
        validate: bool = True,
    ) -> dict[str, Any] | None:
        """Build GeoJSON from dicts containing lon/lat keys."""
        pairs: list[list[Any]] = []
        for item in coords:
            if not isinstance(item, dict):
                continue
            lon = item.get(lon_key)
            lat = item.get(lat_key)
            if lon is None or lat is None:
                continue
            pairs.append([lon, lat])
        return GeometryService.geometry_from_coordinate_pairs(
            pairs,
            allow_point=allow_point,
            dedupe=dedupe,
            validate=validate,
        )

    @staticmethod
    def feature_from_geometry(
        geometry: dict[str, Any] | None,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build a GeoJSON Feature from geometry and properties."""
        return {
            "type": "Feature",
            "geometry": geometry,
            "properties": properties or {},
        }


def coerce_coordinate_pair(value: Any) -> list[float] | None:
    """Coerce a coordinate-like value to a valid [lon, lat] pair."""
    raw_pair: Any = value
    if isinstance(value, dict):
        lon = value.get("lon")
        if lon is None:
            lon = value.get("lng")
        if lon is None:
            lon = value.get("longitude")
        lat = value.get("lat")
        if lat is None:
            lat = value.get("latitude")
        raw_pair = [lon, lat]

    is_valid, pair = GeometryService.validate_coordinate_pair(raw_pair)
    if not is_valid or pair is None:
        return None
    return pair


def normalize_coordinate_list(coords: list[Any]) -> list[list[float]]:
    """Normalize a coordinate list and drop adjacent duplicates."""
    if not isinstance(coords, list):
        return []
    normalized: list[list[float]] = []
    for coord in coords:
        pair = coerce_coordinate_pair(coord)
        if pair is None:
            continue
        if not normalized or pair != normalized[-1]:
            normalized.append(pair)
    return normalized


def extract_line_sequences(
    geometry: dict[str, Any] | None,
    *,
    include_point: bool = False,
) -> list[list[list[float]]]:
    """
    Extract normalized line coordinate sequences from GeoJSON geometry.

    Returns a list of coordinate lists. For Point geometry, returns a
    single one-point sequence only when include_point=True.
    """
    if not isinstance(geometry, dict):
        return []

    geom_type = geometry.get("type")
    coords = geometry.get("coordinates")
    if geom_type == "LineString":
        line = normalize_coordinate_list(coords if isinstance(coords, list) else [])
        return [line] if len(line) >= 2 else []

    if geom_type == "MultiLineString" and isinstance(coords, list):
        lines: list[list[list[float]]] = []
        for line_coords in coords:
            line = normalize_coordinate_list(
                line_coords if isinstance(line_coords, list) else []
            )
            if len(line) >= 2:
                lines.append(line)
        return lines

    if include_point and geom_type == "Point":
        pair = coerce_coordinate_pair(coords)
        return [[pair]] if pair is not None else []

    return []


def flatten_line_coordinates(
    geometry: dict[str, Any] | None,
    *,
    include_point: bool = False,
) -> list[list[float]]:
    """Flatten normalized line sequences into one continuous coordinate list."""
    sequences = extract_line_sequences(geometry, include_point=include_point)
    if not sequences:
        return []

    flattened: list[list[float]] = []
    for line in sequences:
        if not line:
            continue
        if flattened and flattened[-1] == line[0]:
            flattened.extend(line[1:])
        else:
            flattened.extend(line)
    return normalize_coordinate_list(flattened)


def bboxes_intersect(
    left: Sequence[float],
    right: Sequence[float],
) -> bool:
    """Return whether two [min_lon, min_lat, max_lon, max_lat] boxes overlap."""
    return not (
        float(left[2]) < float(right[0])
        or float(right[2]) < float(left[0])
        or float(left[3]) < float(right[1])
        or float(right[3]) < float(left[1])
    )


def is_lonlat_bounds(bounds: Sequence[Any] | None) -> bool:
    """Return whether bounds look like [min_lon, min_lat, max_lon, max_lat]."""
    if not bounds or len(bounds) != 4:
        return False
    try:
        min_x, min_y, max_x, max_y = (
            float(bounds[0]),
            float(bounds[1]),
            float(bounds[2]),
            float(bounds[3]),
        )
    except (TypeError, ValueError, IndexError):
        return False
    return (
        -180.0 <= min_x <= 180.0
        and -180.0 <= max_x <= 180.0
        and -90.0 <= min_y <= 90.0
        and -90.0 <= max_y <= 90.0
        and min_x <= max_x
        and min_y <= max_y
    )


def _collect_polygon_parts(geojson: dict[str, Any]) -> list[BaseGeometry]:
    from shapely.geometry import shape

    geo_type = str(geojson.get("type") or "").strip()
    if geo_type == "FeatureCollection":
        features = geojson.get("features")
        if not isinstance(features, list):
            return []
        geometries: list[Any] = []
        for feature in features:
            if isinstance(feature, dict):
                geometries.extend(_collect_polygon_parts(feature))
        return geometries

    if geo_type == "Feature":
        geometry = geojson.get("geometry")
        if isinstance(geometry, dict):
            return _collect_polygon_parts(geometry)
        return []

    if geo_type not in {"Polygon", "MultiPolygon"}:
        return []

    try:
        parsed = shape(geojson)
    except Exception:
        logger.warning("Failed to parse polygon geometry", exc_info=True)
        return []
    if parsed.is_empty:
        return []
    return [parsed]


def extract_polygon_geometry_from_geojson(value: Any) -> BaseGeometry | None:
    """Parse polygonal geometry from GeoJSON geometry/Feature/FeatureCollection."""
    from shapely.ops import unary_union

    geojson: dict[str, Any] | None = None
    if isinstance(value, dict):
        geojson = value
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            geojson = parsed

    if geojson is None:
        return None

    geometries = _collect_polygon_parts(geojson)
    if not geometries:
        return None

    merged = geometries[0] if len(geometries) == 1 else unary_union(geometries)

    polygonal = extract_polygonal_geometry(merged)
    if polygonal is None:
        return None
    fixed = validate_and_fix_geometry(polygonal)
    return fixed if fixed is not None else polygonal


def extract_line_geometry(geometry: BaseGeometry | None) -> BaseGeometry | None:
    """Extract only LineString/MultiLineString parts from a Shapely geometry."""
    from shapely.geometry import MultiLineString

    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in {"LineString", "MultiLineString"}:
        return geometry
    if geometry.geom_type != "GeometryCollection":
        return None

    parts: list[Any] = []
    for part in geometry.geoms:
        line_part = extract_line_geometry(part)
        if line_part is None:
            continue
        if line_part.geom_type == "LineString":
            parts.append(line_part)
        elif line_part.geom_type == "MultiLineString":
            parts.extend(list(line_part.geoms))

    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return MultiLineString([list(line.coords) for line in parts])


def extract_polygonal_geometry(geometry: BaseGeometry | None) -> BaseGeometry | None:
    """Extract only Polygon/MultiPolygon parts from a Shapely geometry."""
    from shapely.geometry import MultiPolygon

    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in {"Polygon", "MultiPolygon"}:
        return geometry
    if geometry.geom_type != "GeometryCollection":
        return None

    polygons: list[Any] = []
    for part in geometry.geoms:
        polygon_part = extract_polygonal_geometry(part)
        if polygon_part is None:
            continue
        if polygon_part.geom_type == "Polygon":
            polygons.append(polygon_part)
        elif polygon_part.geom_type == "MultiPolygon":
            polygons.extend(list(polygon_part.geoms))

    if not polygons:
        return None
    if len(polygons) == 1:
        return polygons[0]
    return MultiPolygon(polygons)


def clip_lines_to_polygon(
    line_geometry: BaseGeometry | None,
    clip_polygon: BaseGeometry | None,
) -> BaseGeometry | None:
    """Clip a line geometry to a polygon and keep only linear output."""
    if line_geometry is None or clip_polygon is None:
        return None
    if line_geometry.is_empty or clip_polygon.is_empty:
        return None
    if line_geometry.geom_type not in {"LineString", "MultiLineString"}:
        return None

    try:
        intersection = line_geometry.intersection(clip_polygon)
    except Exception:
        logger.warning("Failed clipping line geometry to polygon", exc_info=True)
        return None
    return extract_line_geometry(intersection)


def bounding_box_polygon(geometry: BaseGeometry | None) -> dict[str, Any] | None:
    """Return a GeoJSON polygon for the geometry bounds."""
    if geometry is None or geometry.is_empty:
        return None

    min_lon, min_lat, max_lon, max_lat = geometry.bounds
    if min_lon >= max_lon or min_lat >= max_lat:
        return None

    return {
        "type": "Polygon",
        "coordinates": [
            [
                [min_lon, min_lat],
                [max_lon, min_lat],
                [max_lon, max_lat],
                [min_lon, max_lat],
                [min_lon, min_lat],
            ],
        ],
    }


def validate_and_fix_geometry(geometry: BaseGeometry | None) -> BaseGeometry | None:
    """Return a valid geometry or None when it cannot be repaired safely."""
    if geometry is None or geometry.is_empty:
        return None
    if geometry.is_valid:
        return geometry

    try:
        fixed = make_valid(geometry)
    except Exception:
        return None
    if fixed is None or fixed.is_empty or not fixed.is_valid:
        return None
    return fixed


def sanitize_geojson_geometry(
    geojson_data: Any,
    *,
    allow_point: bool = True,
    allow_linestring: bool = True,
    dedupe: bool = True,
) -> dict[str, Any] | None:
    """
    Normalize geometry to a valid GeoJSON Point/LineString when possible.

    Returns None when geometry is missing or cannot be salvaged.
    """
    geojson = GeometryService.parse_geojson(geojson_data)
    if not isinstance(geojson, dict):
        return None

    geom_type = geojson.get("type")
    coords = geojson.get("coordinates")

    if geom_type == "Point":
        if not allow_point:
            return None
        is_valid, pair = GeometryService.validate_coordinate_pair(coords)
        if not is_valid or pair is None:
            return None
        return {"type": "Point", "coordinates": pair}

    def _append_pair(
        target: list[list[float]],
        value: Any,
        *,
        dedupe_adjacent: bool,
    ) -> None:
        is_valid, pair = GeometryService.validate_coordinate_pair(value)
        if not is_valid or pair is None:
            return
        if dedupe_adjacent and target and target[-1] == pair:
            return
        target.append(pair)

    if geom_type == "LineString":
        if not allow_linestring or not isinstance(coords, list):
            return None
        cleaned: list[list[float]] = []
        for coord in coords:
            _append_pair(cleaned, coord, dedupe_adjacent=dedupe)
        if len(cleaned) >= 2:
            return {"type": "LineString", "coordinates": cleaned}
        if len(cleaned) == 1 and allow_point:
            return {"type": "Point", "coordinates": cleaned[0]}
        return None

    if geom_type == "MultiLineString":
        if not allow_linestring or not isinstance(coords, list):
            return None
        valid_lines: list[list[list[float]]] = []
        flattened_for_point: list[list[float]] = []
        for line in coords:
            if not isinstance(line, list):
                continue
            cleaned_line: list[list[float]] = []
            for coord in line:
                _append_pair(cleaned_line, coord, dedupe_adjacent=dedupe)
                if allow_point:
                    _append_pair(flattened_for_point, coord, dedupe_adjacent=dedupe)
            if len(cleaned_line) >= 2:
                valid_lines.append(cleaned_line)

        if len(valid_lines) >= 2:
            return {"type": "MultiLineString", "coordinates": valid_lines}
        if len(valid_lines) == 1:
            return {"type": "LineString", "coordinates": valid_lines[0]}
        if len(flattened_for_point) == 1 and allow_point:
            return {"type": "Point", "coordinates": flattened_for_point[0]}
        return None

    return None


def sanitize_geojson_point(value: Any) -> dict[str, Any] | None:
    """Normalize any geo input to a valid GeoJSON Point."""
    geometry = sanitize_geojson_geometry(
        value,
        allow_point=True,
        allow_linestring=False,
    )
    if not geometry:
        return None
    if geometry.get("type") != "Point":
        return None
    return geometry


def derive_geo_points(
    gps: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Derive start and destination GeoJSON points from GPS geometry."""
    if not gps or not isinstance(gps, dict):
        return None, None
    gps_type = gps.get("type")
    coords = gps.get("coordinates")

    if gps_type == "Point" and coords and len(coords) >= 2:
        geo_point = {"type": "Point", "coordinates": [coords[0], coords[1]]}
        return geo_point, geo_point

    if (
        gps_type == "LineString"
        and coords
        and isinstance(coords, list)
        and len(coords) >= 2
    ):
        start_coords = coords[0]
        end_coords = coords[-1]
        if (
            isinstance(start_coords, list)
            and len(start_coords) >= 2
            and isinstance(end_coords, list)
            and len(end_coords) >= 2
        ):
            return (
                {"type": "Point", "coordinates": [start_coords[0], start_coords[1]]},
                {"type": "Point", "coordinates": [end_coords[0], end_coords[1]]},
            )
    return None, None


def get_local_transformers(
    geom: BaseGeometry,
) -> tuple[
    Callable[[float, float], tuple[float, float]],
    Callable[[float, float], tuple[float, float]],
]:
    """
    Build local azimuthal equidistant transformers centered on the geometry.

    Returns (to_meters, to_wgs84) callables.
    """
    centroid = geom.centroid
    lon = float(centroid.x)
    lat = float(centroid.y)

    local_crs = pyproj.CRS.from_proj4(
        f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs",
    )
    to_meters = pyproj.Transformer.from_crs(
        WGS84,
        local_crs,
        always_xy=True,
    ).transform
    to_wgs84 = pyproj.Transformer.from_crs(
        local_crs,
        WGS84,
        always_xy=True,
    ).transform
    return to_meters, to_wgs84


def geodesic_distance_meters(
    lon1: float,
    lat1: float,
    lon2: float,
    lat2: float,
) -> float:
    """Return the geodesic distance between two lon/lat points in meters."""
    _, _, dist = GEOD.inv(lon1, lat1, lon2, lat2)
    return abs(dist)


def _line_length_meters(coords: list[tuple[float, float]]) -> float:
    if len(coords) < 2:
        return 0.0
    lons, lats = zip(*(point[:2] for point in coords), strict=True)
    return abs(GEOD.line_length(lons, lats))


def geodesic_length_meters(geom: BaseGeometry) -> float:
    """Return the geodesic length of a LineString or MultiLineString in meters."""
    if geom.is_empty:
        return 0.0
    geom_type = geom.geom_type
    if geom_type == "LineString":
        return _line_length_meters(list(geom.coords))
    if geom_type == "MultiLineString":
        return sum(_line_length_meters(list(line.coords)) for line in geom.geoms)
    return 0.0


def buffer_polygon_for_routing(
    polygon: Any,
    buffer_ft: float,
    *,
    feet_per_meter: float = FEET_PER_METER,
) -> Any:
    """Buffer a WGS84 polygon by feet (project to UTM, buffer, reproject)."""
    if buffer_ft <= 0:
        return polygon
    try:
        import geopandas as gpd
        import osmnx as ox

        buffer_m = buffer_ft / feet_per_meter
        gdf = gpd.GeoDataFrame(geometry=[polygon], crs="EPSG:4326")
        projected = ox.projection.project_gdf(gdf)
        buffered = projected.geometry.iloc[0].buffer(buffer_m)
        buffered_gdf = gpd.GeoDataFrame(geometry=[buffered], crs=projected.crs)
        return buffered_gdf.to_crs("EPSG:4326").geometry.iloc[0]
    except Exception as exc:
        logger.warning("Routing buffer failed, using original polygon: %s", exc)
        return polygon


def segment_midpoint(coords: list[list[float]]) -> tuple[float, float] | None:
    """Midpoint (lon, lat) for a LineString coordinate list."""
    if not coords or len(coords) < 2:
        return None
    try:
        from shapely.geometry import LineString

        ls = LineString(coords)
        mid = ls.interpolate(0.5, normalized=True)
        return (float(mid.x), float(mid.y))
    except Exception:
        try:
            mx = float((coords[0][0] + coords[-1][0]) / 2.0)
            my = float((coords[0][1] + coords[-1][1]) / 2.0)
        except Exception:
            return None
        else:
            return (mx, my)


def calculate_max_route_gap(route_coords: list[list[float]]) -> float:
    """Maximum haversine gap between consecutive route coordinates in feet."""
    max_gap = 0.0
    for idx in range(1, len(route_coords)):
        prev = route_coords[idx - 1]
        cur = route_coords[idx]
        if len(prev) < 2 or len(cur) < 2:
            continue
        d_miles = GeometryService.haversine_distance(
            prev[0],
            prev[1],
            cur[0],
            cur[1],
            unit="miles",
        )
        d_ft = d_miles * 5280.0
        max_gap = max(max_gap, d_ft)
    return max_gap


def log_jump_distance(
    old_node: int,
    new_node: int,
    node_xy: dict[int, tuple[float, float]],
) -> None:
    """Log distance of jump between disconnected components."""
    old_xy = node_xy.get(old_node)
    new_xy = node_xy.get(new_node)
    if old_xy and new_xy:
        jump_dist = GeometryService.haversine_distance(
            old_xy[0],
            old_xy[1],
            new_xy[0],
            new_xy[1],
            unit="miles",
        )
        logger.warning(
            "Route contains %.2f mile gap between disconnected components "
            "(nodes %d -> %d). Run bridge_disconnected_clusters() to fix.",
            jump_dist,
            old_node,
            new_node,
        )


def extract_timestamps_for_coordinates(
    coordinates: list[list[float]],
    trip_data: dict[str, Any],
) -> list[int | None]:
    """
    Extract timestamps for coordinates, interpolating if necessary.

    Args:
        coordinates: List of [lon, lat] coordinates
        trip_data: Trip data containing optional timestamp info

    Returns:
        List of elapsed seconds (relative to first point) or None values
    """
    from core.date_utils import parse_timestamp

    timestamps: list[int | None] = []

    def _normalize_timestamp(value: Any) -> int | None:
        if isinstance(value, str):
            parsed = parse_timestamp(value)
            return int(parsed.timestamp()) if parsed else None
        if hasattr(value, "timestamp"):
            return int(value.timestamp())
        if isinstance(value, int | float):
            return int(value)
        return None

    def _to_elapsed(values: list[int]) -> list[int]:
        if not values:
            return []
        start = values[0]
        return [int(v - start) for v in values]

    trip_coords = trip_data.get("coordinates", [])
    if trip_coords and len(trip_coords) == len(coordinates):
        for coord_obj in trip_coords:
            if isinstance(coord_obj, dict) and "timestamp" in coord_obj:
                timestamps.append(_normalize_timestamp(coord_obj["timestamp"]))
            else:
                timestamps.append(None)

        if all(t is not None for t in timestamps):
            return _to_elapsed([t for t in timestamps if t is not None])
        timestamps = []

    start_time = trip_data.get("startTime")
    end_time = trip_data.get("endTime")

    if start_time and end_time:
        if isinstance(start_time, str):
            start_time = parse_timestamp(start_time)
        if isinstance(end_time, str):
            end_time = parse_timestamp(end_time)

        if start_time and end_time:
            start_ts = int(start_time.timestamp())
            end_ts = int(end_time.timestamp())
            duration = end_ts - start_ts
            if duration < 0:
                return [None] * len(coordinates)

            if len(coordinates) > 1:
                for i in range(len(coordinates)):
                    ratio = i / (len(coordinates) - 1)
                    timestamps.append(int(duration * ratio))
            else:
                timestamps.append(0)

            return timestamps

    return [None] * len(coordinates)
