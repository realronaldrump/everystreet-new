"""Read-only odometer calibration from independent measurements for one vehicle."""

from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from math import isfinite

from core.date_utils import parse_timestamp
from db.models import Trip

from .fuel import resolve_fuel_vehicle
from .records import fillup_rows, fleet, page, read_rows, vehicle_key
from .windows import HISTORY, boundary, bounds, window_info, zone


def readings(trips):
    points = []
    for trip in trips:
        for side in ("start", "end"):
            value = trip.get(side + "Odometer")
            when = parse_timestamp(trip.get(side + "Time"))
            if (
                when
                and isinstance(value, float | int)
                and isfinite(value)
                and value > 0
            ):
                points.append((when, value, str(trip["_id"]), side))
    return sorted(points, key=lambda p: p[0])


def device_at(points, when):
    if not points or when < points[0][0]:
        return None
    i = bisect_right(points, when, key=lambda p: p[0])
    a = points[i - 1]
    b = points[i] if i < len(points) else None
    if b and a[2] == b[2] and a[3] == "start" and b[3] == "end" and b[1] >= a[1]:
        progress = (when - a[0]) / (b[0] - a[0])
        return a[1] + (b[1] - a[1]) * progress, a[2], 0, "within_trip"
    return a[1], a[2], (when - a[0]).total_seconds(), "last_observation"


def calibrations(points, fills):
    anchors = []
    for fill in fills:
        value = fill.get("odometer_miles")
        if (
            not value
            or fill.get("odometer_is_estimated")
            or fill.get("odometer_source") != "manual"
            or not fill.get("fillup_time")
        ):
            continue
        when = parse_timestamp(fill["fillup_time"])
        raw = device_at(points, when)
        if not raw or raw[2] > 1800:
            continue
        anchors.append(
            {
                "time": when,
                "fillup_id": fill["id"],
                "trip_id": raw[1],
                "observed_miles": value,
                "bouncie_miles": round(raw[0], 3),
                "correction_miles": value - raw[0],
                "gap_seconds": raw[2],
            }
        )
    return sorted(anchors, key=lambda a: a["time"])


def correction_at(anchors, when):
    if not anchors:
        return None, "no_manual_reference"
    i = bisect_right(anchors, when, key=lambda a: a["time"])
    if not i or i == len(anchors) or anchors[i - 1]["time"] == when:
        anchor = anchors[max(0, i - 1)]
        return anchor["correction_miles"], "measured" if anchor[
            "time"
        ] == when else "nearest_offset_extrapolated"
    a, b = anchors[i - 1 : i + 1]
    progress = (when - a["time"]) / (b["time"] - a["time"])
    return (1 - progress) * a["correction_miles"] + progress * b[
        "correction_miles"
    ], "offset_interpolated"


def estimate(points, anchors, when):
    device = device_at(points, when)
    if not device:
        return {
            "at": when.isoformat(),
            "estimated_miles": None,
            "reason": "No earlier device reading",
        }
    correction, method = correction_at(anchors, when)
    return {
        "at": when.isoformat(),
        "trip_id": device[1],
        "device_basis": device[3],
        "reading_age_seconds": device[2],
        "bouncie_miles": round(device[0], 3),
        "correction_miles": round(correction, 3) if correction is not None else None,
        "estimated_miles": round(device[0] + correction, 3)
        if correction is not None
        else None,
        "calibration": method,
    }


def crossing(points, anchors, miles):
    if not isfinite(miles) or miles < 0:
        raise ValueError("Use a finite nonnegative milestone")
    previous = None
    for point in points:
        delta, method = correction_at(anchors, point[0])
        if delta is None:
            return {"status": "no_manual_reference"}
        value = point[1] + delta
        if value >= miles:
            if not previous and value > miles:
                return {"status": "already_above_at_first_observation"}
            same_trip = previous and previous[0][2] == point[2]
            when = point[0] if value == miles else None
            if same_trip and previous[1] < miles:
                when = previous[0][0] + (point[0] - previous[0][0]) * (
                    (miles - previous[1]) / (value - previous[1])
                )
            return {
                "status": "estimated" if when else "between_recordings",
                "milestone_miles": miles,
                "trip_id": point[2] if when else None,
                "estimated_at": when.isoformat() if when else None,
                "from_time": previous[0][0].isoformat() if previous else None,
                "through_time": point[0].isoformat(),
                "calibration": method,
            }
        previous = point, value
    return {"status": "not_observed"}


async def vehicle_history(
    view,
    vehicle_id,
    start,
    end,
    timezone,
    at,
    milestone_miles,
    min_odometer,
    max_odometer,
    offset,
    limit,
):
    tz = zone(timezone)
    vehicles = await fleet()
    if view == "vehicles":
        return page(
            sorted(vehicles.values(), key=lambda v: v["vehicle_id"]), offset, limit
        )
    key = await vehicle_key(vehicle_id)
    if view == "fillups":
        low, high = bounds(start, end, timezone)
        rows = await fillup_rows(tz, low, high, key)
        rows = [
            row
            for row in rows
            if (
                min_odometer is None
                or (
                    row["odometer_miles"] is not None
                    and row["odometer_miles"] >= min_odometer
                )
            )
            and (
                max_odometer is None
                or (
                    row["odometer_miles"] is not None
                    and row["odometer_miles"] <= max_odometer
                )
            )
        ]
        return {"window": window_info(low, high, timezone), **page(rows, offset, limit)}
    key = key or (await resolve_fuel_vehicle()).imei
    trips = await read_rows(
        Trip,
        {**HISTORY, "imei": key},
        {"startOdometer": 1, "endOdometer": 1, "startTime": 1, "endTime": 1},
    )
    points = readings(trips)
    anchors = calibrations(points, await fillup_rows(tz, imei=key))
    when = boundary(at, timezone, end=True) if at else datetime.now(UTC)
    if at and len(at) == 10:
        when -= timedelta(microseconds=1)
    if when.astimezone(tz).date() > datetime.now(tz).date() or (
        at and len(at) != 10 and when > datetime.now(UTC)
    ):
        raise ValueError("Use a historical date")
    low, high = bounds(start, end, timezone)
    rows = [
        {
            **anchor,
            "time": anchor["time"].isoformat(),
            "correction_miles": round(anchor["correction_miles"], 3),
        }
        for anchor in reversed(anchors)
        if (not low or anchor["time"] >= low) and (not high or anchor["time"] < high)
    ]
    return {
        "vehicle": vehicles[key],
        "estimate": estimate(points, anchors, min(when, datetime.now(UTC))),
        "milestone": crossing(points, anchors, milestone_miles)
        if milestone_miles is not None
        else None,
        "method": "Manual, nonestimated fills within a trip or up to 30 minutes after a reading. Add correction to Bouncie. Linear between anchors, constant outside. Extrapolation can be unreliable, especially across resets. No raw readings changed.",
        "calibration_count": len(anchors),
        "window": window_info(low, high, timezone),
        **page(rows, offset, limit),
    }
