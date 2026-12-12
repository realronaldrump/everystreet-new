"""Small public projections shared by the analytical reads."""

from __future__ import annotations

from datetime import datetime

from beanie import PydanticObjectId

from core.date_utils import parse_timestamp
from core.spatial import coerce_coordinate_pair, geodesic_distance_meters
from db.models import GasFillup, Place, RecurringRoute, Trip, Vehicle

from .fuel import public_fillup
from .trip_data import SUMMARY_PROJECTION, trip_summary
from .windows import HISTORY, date_filter

MAX_INPUT = 50000


async def read_rows(model, query, projection, *, sort=None, maximum=MAX_INPUT):
    cursor = model.get_pymongo_collection().find(query, projection, max_time_ms=12000)
    if sort:
        cursor = cursor.sort(sort)
    rows = await cursor.limit(maximum + 1).to_list(None)
    if len(rows) > maximum:
        raise ValueError("Too many source rows. Narrow the date window or area.")
    return rows


async def place_names():
    return {
        str(row["_id"]): row.get("name")
        for row in await read_rows(Place, {}, {"name": 1})
    }


async def fleet():
    return {
        row["imei"]: {
            "vehicle_id": str(row["_id"]),
            "vehicle_name": row.get("custom_name")
            or row.get("bouncie_nickname")
            or row.get("make"),
            "make": row.get("make"),
            "model": row.get("model"),
            "year": row.get("year"),
            "active": row.get("is_active", True),
        }
        for row in await read_rows(
            Vehicle,
            {},
            dict.fromkeys(
                [
                    "imei",
                    "custom_name",
                    "bouncie_nickname",
                    "make",
                    "model",
                    "year",
                    "is_active",
                ],
                1,
            ),
        )
    }


async def vehicle_ids():
    return {key: item["vehicle_id"] for key, item in (await fleet()).items()}


async def vehicle_key(vehicle_id):
    if vehicle_id is None:
        return None
    if not PydanticObjectId.is_valid(vehicle_id):
        raise ValueError("Use a vehicle_id from get_vehicle_history")
    vehicle = await Vehicle.get_pymongo_collection().find_one(
        {"_id": PydanticObjectId(vehicle_id)}, {"imei": 1}
    )
    if not vehicle:
        raise ValueError("Vehicle not found")
    return vehicle["imei"]


def page(rows, offset, limit, maximum=100):
    if offset < 0 or not 1 <= limit <= maximum:
        raise ValueError(f"Use a nonnegative offset and a limit from 1 to {maximum}")
    return {
        "rows": rows[offset : offset + limit],
        "total": len(rows),
        "offset": offset,
        "next_offset": offset + limit if len(rows) > offset + limit else None,
    }


def calendar_fields(when: datetime | None, tz):
    if not when:
        return dict.fromkeys(["date", "month", "year", "weekday", "hour"])
    local = when.astimezone(tz)
    return {
        "date": local.date().isoformat(),
        "month": local.strftime("%Y-%m"),
        "year": local.year,
        "weekday": local.strftime("%A"),
        "hour": local.hour,
    }


def point(row, start=False):
    geo = row.get("startGeoPoint" if start else "destinationGeoPoint") or {}
    location = row.get("startLocation" if start else "destination")
    coords = geo.get("coordinates")
    if not coords and isinstance(location, dict):
        coords = location.get("coordinates")
    return coerce_coordinate_pair(coords) if coords else None


async def trip_rows(tz, low=None, high=None, *, endpoints=False, imei=None):
    query = dict(HISTORY)
    if low or high:
        query["startTime"] = date_filter(low, high)
    if imei:
        query["imei"] = imei
    projection = {
        **SUMMARY_PROJECTION,
        "startGeoPoint": 1,
        "destinationGeoPoint": 1,
        "hardBrakingCounts": 1,
        "hardAccelerationCounts": 1,
        "startOdometer": 1,
        "endOdometer": 1,
    }
    names = await place_names()
    vehicles = await vehicle_ids()
    rows = await read_rows(Trip, query, projection, sort=[("startTime", 1), ("_id", 1)])
    results = []
    for row in rows:
        start, end = (
            parse_timestamp(row.get("startTime")),
            parse_timestamp(row.get("endTime")),
        )
        origin, dest = point(row, True), point(row)
        direct = (
            geodesic_distance_meters(*origin, *dest) / 1609.344
            if origin and dest
            else None
        )
        miles = row.get("distance")
        summary = trip_summary(row, names, vehicles)
        summary.update(calendar_fields(start, tz))
        summary.update(
            {
                "duration_seconds": (end - start).total_seconds()
                if start and end
                else None,
                "hard_braking_count": row.get("hardBrakingCounts"),
                "hard_acceleration_count": row.get("hardAccelerationCounts"),
                "start_odometer_miles": row.get("startOdometer"),
                "end_odometer_miles": row.get("endOdometer"),
                "straight_line_miles": direct,
                "distance_over_straight_line_miles": miles - direct
                if direct is not None and isinstance(miles, int | float)
                else None,
                "distance_ratio": miles / direct
                if direct and isinstance(miles, int | float)
                else None,
            }
        )
        if endpoints:
            summary.update(
                _origin=origin,
                _destination=dest,
                _start=start,
                _end=end,
                _vehicle=row.get("imei"),
            )
        results.append(summary)
    return results


async def route_rows():
    projection = dict.fromkeys(
        [
            "auto_name",
            "name",
            "trip_count",
            "duration_sec_avg",
            "duration_sec_median",
            "first_start_time",
            "last_start_time",
            "distance_miles_avg",
            "distance_miles_median",
            "cost_usd_avg",
            "fuel_gal_avg",
            "start_place_id",
            "end_place_id",
            "is_recurring",
            "is_hidden",
        ],
        1,
    )
    rows = await read_rows(RecurringRoute, {"is_active": True}, projection)
    for row in rows:
        row["id"] = str(row.pop("_id"))
        row["display_name"] = row.get("name") or row.get("auto_name")
        for key in ("first_start_time", "last_start_time"):
            if row.get(key):
                row[key] = parse_timestamp(row[key]).isoformat()
    return rows


async def fillup_rows(tz, low=None, high=None, imei=None):
    vehicles = await vehicle_ids()
    query = {"imei": imei} if imei else {}
    if low or high:
        query["fillup_time"] = date_filter(low, high)
    fills = (
        await GasFillup.find(query)
        .sort([("fillup_time", -1), ("_id", -1)])
        .limit(MAX_INPUT + 1)
        .to_list()
    )
    if len(fills) > MAX_INPUT:
        raise ValueError("Narrow the fill-up date window")
    return [
        {
            **public_fillup(f),
            **calendar_fields(parse_timestamp(f.fillup_time), tz),
            "vehicle_id": vehicles.get(f.imei),
            "entry_source": f.entry_source,
            "latitude": f.latitude,
            "longitude": f.longitude,
        }
        for f in fills
    ]
