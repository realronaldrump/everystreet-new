"""County and city exploration using the same shapes and trip policy as Region Explorer."""

import asyncio
import math

from shapely.geometry import Point, box, mapping, shape
from shapely.ops import nearest_points

from core.spatial import coerce_coordinate_pair, geodesic_distance_meters
from county.services.county_data_service import get_county_topology_document
from county.services.topojson_utils import topojson_to_geojson
from db.aggregation import aggregate_to_list
from db.models import CityBoundary, CityVisitedCache, CountyVisitedCache, Trip
from geo_coverage.services.geo_coverage_service import (
    _county_fips,
    _extract_stop_points,
    _GeometryProjection,
    _select_trip_geometry,
    _valid_boundary_geometry,
    miles_inside,
)

from .records import page, read_rows
from .windows import HISTORY


def boundary_page(geometry, offset, limit):
    polygons = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        polygons = [polygons]
    vertices = [
        {"polygon": i, "ring": j, "vertex": k, "coordinates": xy}
        for i, polygon in enumerate(polygons)
        for j, ring in enumerate(polygon)
        for k, xy in enumerate(ring)
    ]
    return {
        "type": geometry["type"],
        "order": ["longitude", "latitude"],
        **page(vertices, offset, limit, 250),
    }


def county_rows(topology, region_id, near):
    rows = []
    for feature in topojson_to_geojson(topology, "counties"):
        key = _county_fips(feature["id"])
        if not key or (region_id and region_id != key):
            continue
        row = {
            "_id": key,
            "name": feature["properties"].get("name"),
            "state_fips": key[:2],
        }
        if region_id:
            row["geometry"] = feature["geometry"]
        if near:
            boundary = _valid_boundary_geometry(feature["geometry"])
            if boundary is None:
                continue
            closest = nearest_points(Point(near), boundary)[1]
            row["distance_meters"] = geodesic_distance_meters(
                *near, closest.x, closest.y
            )
        rows.append(row)
    return rows


async def region_list(level, region_id=None, near=None, state_fips=None):
    if level == "county":
        cache = await CountyVisitedCache.get("visited_counties")
        topology = await get_county_topology_document(ensure_available=False)
        if not cache or not topology:
            raise ValueError("County data is not ready")
        regions = await asyncio.to_thread(
            county_rows, topology["topology"], region_id, near
        )
        visits, stops = cache.counties, cache.stopped_counties
    else:
        cache = await CityVisitedCache.get("visited_cities")
        if not cache:
            raise ValueError("City data is not ready")
        visits, stops = cache.cities, cache.stopped_cities
        query = {"_id": region_id} if region_id else {}
        if state_fips:
            query["state_fips"] = state_fips
        projection = {"name": 1, "state_name": 1, "state_fips": 1}
        if region_id:
            projection["geometry"] = 1
        if near:
            regions = await aggregate_to_list(
                CityBoundary,
                [
                    {
                        "$geoNear": {
                            "key": "geometry",
                            "near": {"type": "Point", "coordinates": near},
                            "spherical": True,
                            "query": query,
                            "distanceField": "distance_meters",
                        }
                    },
                    {"$project": {**projection, "distance_meters": 1}},
                ],
                maxTimeMS=12000,
            )
        else:
            regions = await read_rows(CityBoundary, query, projection)
    rows = []
    geometry = None
    for r in regions:
        key = r["_id"]
        fips = r["state_fips"]
        if state_fips and fips != state_fips:
            continue
        data = visits.get(key, {})
        stop = stops.get(key, {})
        rows.append(
            {
                "region_id": key,
                "name": r.get("name"),
                "state_fips": fips,
                "state": r.get("state_name")
                or cache.state_rollups.get(fips, {}).get("stateName"),
                "first_visit": data.get("firstVisit"),
                "last_visit": data.get("lastVisit"),
                "first_stop": stop.get("firstStop"),
                "last_stop": stop.get("lastStop"),
                "visited": key in visits,
                "stopped": key in stops,
                "visit_count": data.get("tripCount") if data else 0,
                "miles": data.get("miles") if data else 0,
                "distance_miles": round(r["distance_meters"] / 1609.344, 4)
                if near
                else None,
            }
        )
        if region_id:
            geometry = r.get("geometry")
    return rows, geometry, cache.updated_at.isoformat() if cache.updated_at else None


def clip_trip(row, boundary):
    track = row["geometry"]
    geom = shape(track)
    if not geom.intersects(boundary):
        return None
    start, end = row.get("startTime"), row.get("endTime")
    stopped = any(
        boundary.covers(p)
        for p, _ in _extract_stop_points(track, start, end, start or end)
    )
    return {
        "trip_id": str(row["_id"]),
        "start_time": start.isoformat() if start else None,
        "end_time": end.isoformat() if end else None,
        "stopped": stopped,
        "miles": miles_inside(geom, boundary),
    }


def _clip_batch(rows, boundary):
    clipped = []
    for row in rows:
        track = _select_trip_geometry(_GeometryProjection.model_validate(row))
        if track:
            clipped.append(clip_trip({**row, "geometry": track}, boundary))
    return clipped


async def region_trips(geometry):
    boundary = _valid_boundary_geometry(geometry)
    if boundary is None:
        raise ValueError("Region boundary unavailable")
    # An indexed bounding box keeps complex polygons out of Mongo's query
    # parser. Clip the preferred shape precisely, including repeated passes.
    intersects = {"$geoIntersects": {"$geometry": mapping(box(*boundary.bounds))}}
    pipeline = [
        {
            "$match": {
                **HISTORY,
                "$or": [{"gps": intersects}, {"matchedGps": intersects}],
            }
        },
        {
            "$project": {
                "startTime": 1,
                "endTime": 1,
                "gps": 1,
                "matchedGps": 1,
                "matchStatus": 1,
                "matchConfidence": 1,
                "matched_at": 1,
            }
        },
        {"$limit": 50001},
    ]
    cursor = await Trip.get_pymongo_collection().aggregate(
        pipeline, maxTimeMS=20000, batchSize=100
    )
    rows = []
    count = 0
    while batch := await cursor.to_list(100):
        count += len(batch)
        if count > 50000:
            raise ValueError("Region exceeds the single-query trip limit")
        clipped = await asyncio.to_thread(_clip_batch, batch, boundary)
        rows.extend(row for row in clipped if row)
    return sorted(
        rows, key=lambda r: (r["start_time"] or "", r["trip_id"]), reverse=True
    )


async def explore(
    level,
    region_id,
    search,
    state_fips,
    status,
    sort,
    latitude,
    longitude,
    view,
    offset,
    limit,
):
    near = None
    if latitude is not None or longitude is not None or sort == "nearest":
        near = coerce_coordinate_pair([longitude, latitude])
        if not near:
            raise ValueError(
                "Supply a valid latitude and longitude for nearest regions"
            )
    if view != "regions" and not region_id:
        raise ValueError("Select one region_id for trips or boundary vertices")
    rows, geometry, updated = await region_list(level, region_id, near, state_fips)
    meta = {
        "level": level,
        "cache_updated_at": updated,
        "method": "One visit per intersecting trip, stops at trip endpoints. List dates use trip start times. Mileage follows clipped matched or raw geometry. Proximity is approximate distance to the region.",
    }
    if region_id and not rows:
        raise ValueError("Region not found")
    if view == "boundary":
        return {
            **meta,
            "region": rows[0],
            "boundary": boundary_page(geometry, offset, limit),
        }
    if view == "trips":
        trips = await region_trips(geometry)
        return {
            **meta,
            "region": rows[0],
            "intersecting_trip_count": len(trips),
            "miles_inside": math.fsum(row["miles"] for row in trips),
            **page(trips, offset, limit),
        }
    filtered = [
        row
        for row in rows
        if (not search or search.casefold() in (row["name"] or "").casefold())
        and (
            status == "all"
            or (status == "visited" and row["visited"])
            or (status == "unvisited" and not row["visited"])
            or (status == "stopped" and row["stopped"])
            or (status == "passed_through" and row["visited"] and not row["stopped"])
        )
    ]
    filtered.sort(key=lambda r: ((r["name"] or "").casefold(), r["region_id"]))
    if sort == "nearest":
        filtered.sort(key=lambda r: r["distance_miles"])
    elif sort != "name":
        filtered.sort(
            key=lambda r: r[sort] or ("" if sort == "last_visit" else 0), reverse=True
        )
    return {
        **meta,
        "missing_metrics": sum(row["visit_count"] is None for row in filtered),
        **page(filtered, offset, limit),
    }
