"""Visits inferred from consecutive historical trips of the same vehicle."""

import asyncio
from collections import defaultdict

import h3
from shapely import STRtree
from shapely.geometry import Point, shape

from core.spatial import geodesic_distance_meters
from db.models import Place

from .records import calendar_fields, page, read_rows, trip_rows, vehicle_key
from .windows import bounds, window_info, zone


def pair_stops(trips, places, tz, radius, low=None, high=None):
    names = {str(p["_id"]): p.get("name") for p in places}
    polygons = [
        (str(p["_id"]), shape(p["geometry"])) for p in places if p.get("geometry")
    ]
    tree = STRtree([geom for _, geom in polygons])

    def resolve(place_id, point):
        if place_id in names:
            return place_id
        if point:
            matches = tree.query(Point(point), predicate="covered_by")
            if len(matches):
                return polygons[
                    min(matches, key=lambda i: (polygons[i][1].area, polygons[i][0]))
                ][0]
        return None

    # Assign unknown destinations to the nearest previously seen representative,
    # across H3 cell edges. Avoid transitive chains that swallow adjacent blocks.
    cells = defaultdict(list)

    def cluster(point):
        lon, lat = point
        cell = h3.latlng_to_cell(lat, lon, 8)
        nearby = [
            (geodesic_distance_meters(lon, lat, *candidate), key)
            for neighbor in h3.grid_disk(cell, 2)
            for candidate, key in cells.get(neighbor, ())
        ]
        if nearby and min(nearby)[0] <= radius:
            return min(nearby)[1]
        key = f"stop:{lat:.6f},{lon:.6f}"
        cells[cell].append((point, key))
        return key

    following = {}
    next_by_id = {}
    for trip in reversed(trips):
        vehicle = trip["_vehicle"]
        if vehicle:
            next_by_id[trip["id"]] = following.get(vehicle)
            following[vehicle] = trip

    rows = []
    for trip in trips:
        arrival = trip["_end"]
        dest = trip["_destination"]
        if not arrival:
            continue
        place_id = resolve(trip.get("destination_place_id"), dest)
        site = place_id or (cluster(dest) if dest else None)
        if (low and arrival < low) or (high and arrival >= high):
            continue
        later = next_by_id.get(trip["id"])
        depart = None
        method = "no_next_trip"
        gap = None
        if later:
            origin = later["_origin"]
            other = resolve(later.get("start_place_id"), origin)
            if origin and dest:
                gap = geodesic_distance_meters(*dest, *origin)
            if not later["_start"] or later["_start"] < arrival:
                method = "overlap_or_missing_time"
            elif place_id and other and place_id != other:
                method = "different_places"
            elif (place_id and place_id == other) or (
                gap is not None and gap <= radius
            ):
                depart = later["_start"]
                method = (
                    "saved_place" if place_id and place_id == other else "proximity"
                )
            else:
                method = "location_gap"
        rows.append(
            {
                "trip_id": trip["id"],
                "departure_trip_id": later["id"] if depart else None,
                "vehicle_id": trip["vehicle_id"],
                "place_id": place_id,
                "site_id": site,
                "place_name": names.get(place_id),
                "destination": trip["destination_name"],
                "longitude": dest[0] if dest else None,
                "latitude": dest[1] if dest else None,
                "arrival": arrival.isoformat(),
                "departure": depart.isoformat() if depart else None,
                "parked_minutes": (depart - arrival).total_seconds() / 60
                if depart
                else None,
                "overnight": depart.astimezone(tz).date()
                > arrival.astimezone(tz).date()
                if depart
                else None,
                "match": method,
                "separation_meters": round(gap, 1) if gap is not None else None,
                **calendar_fields(arrival, tz),
            }
        )
    return rows


async def stop_rows(tz, low, high, radius=100, imei=None):
    if not 10 <= radius <= 250:
        raise ValueError("Use a radius of 10 to 250 meters")
    places = await read_rows(Place, {}, {"geometry": 1, "name": 1})
    # Pair before filtering so a departure after the requested end is retained.
    trips = await trip_rows(tz, endpoints=True, imei=imei)
    return await asyncio.to_thread(pair_stops, trips, places, tz, radius, low, high)


def stop_summary(rows):
    matched = [r for r in rows if r["departure"]]
    return {
        "arrivals": len(rows),
        "paired_visits": len(matched),
        "distinct_arrival_days": len({r["date"] for r in rows}),
        "distinct_paired_days": len({r["date"] for r in matched}),
        "overnight_stays": sum(r["overnight"] for r in matched),
        "parked_minutes": sum(r["parked_minutes"] for r in matched),
    }


async def visits(
    start,
    end,
    timezone,
    vehicle_id,
    site_id,
    unnamed_only,
    paired_only,
    overnight_only,
    min_minutes,
    radius_meters,
    group_by_site,
    offset,
    limit,
):
    low, high = bounds(start, end, timezone)
    rows = await stop_rows(
        zone(timezone), low, high, radius_meters, await vehicle_key(vehicle_id)
    )
    rows = [
        r
        for r in rows
        if (not site_id or site_id == r["site_id"])
        and (not unnamed_only or not r["place_id"])
        and (not paired_only or r["departure"])
        and (not overnight_only or r["overnight"])
        and (
            min_minutes is None
            or (r["parked_minutes"] is not None and r["parked_minutes"] >= min_minutes)
        )
    ]
    totals = stop_summary(rows)
    rows.sort(key=lambda row: row["arrival"], reverse=True)
    if group_by_site:
        sites = defaultdict(list)
        for row in rows:
            if row["site_id"]:
                sites[row["site_id"]].append(row)
        rows = [
            {
                **{
                    key: group[0][key]
                    for key in (
                        "site_id",
                        "place_name",
                        "destination",
                        "longitude",
                        "latitude",
                    )
                },
                "first_arrival": group[-1]["arrival"],
                "last_arrival": group[0]["arrival"],
                **stop_summary(group),
            }
            for group in sites.values()
        ]
        rows.sort(
            key=lambda row: (
                -row["distinct_arrival_days"],
                -row["arrivals"],
                row["site_id"],
            )
        )
    return {
        "window": window_info(low, high, timezone),
        "summary": totals,
        "radius_meters": radius_meters,
        "method": "Arrival days in the selected timezone. Overnight means crossing local midnight. Parking is inferred until the next same-vehicle departure at the same site. Gaps are unpaired. Unlocated arrivals have no site group.",
        **page(rows, offset, limit),
    }
