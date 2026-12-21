"""Replay a published coverage journal, keeping manual decisions and trips separate."""

from collections import defaultdict

from beanie import PydanticObjectId

from core.date_utils import parse_timestamp
from db.aggregation import aggregate_to_list
from db.models import CoverageArea, CoverageDriveEvent, CoverageJournalEntry, Street
from street_coverage.journal import ensure_journal_rollup
from street_coverage.matching import MATCHING_VERSION

from .records import MAX_INPUT, calendar_fields, page, read_rows
from .windows import bounds, date_filter, window_info, zone


async def traversal_stats(area_id, version, ids=None):
    """Actual trip evidence, independent of any manual status override."""
    query = {
        "area_id": area_id,
        "area_version": version,
        "matching_version": MATCHING_VERSION,
    }
    if ids is not None:
        query["segment_ids"] = {"$in": ids}
    pipeline = [
        {"$match": query},
        {"$project": {"segment_ids": 1, "driven_at": 1}},
        {"$unwind": "$segment_ids"},
    ]
    if ids is not None:
        pipeline.append({"$match": {"segment_ids": {"$in": ids}}})
    # One drive event per (area, version, trip), with unique segment_ids.
    pipeline.append(
        {
            "$group": {
                "_id": "$segment_ids",
                "first": {"$min": "$driven_at"},
                "last": {"$max": "$driven_at"},
                "trip_count": {"$sum": 1},
            }
        }
    )
    return {
        s["_id"]: {
            "first_traversal": s["first"].isoformat(),
            "last_traversal": s["last"].isoformat(),
            "trip_count": s["trip_count"],
        }
        for s in await aggregate_to_list(CoverageDriveEvent, pipeline, maxTimeMS=12000)
    }


NO_TRAVERSALS = {"first_traversal": None, "last_traversal": None, "trip_count": 0}


async def journal_rows(rollup, kind, low=None, high=None):
    query = {
        "area_id": rollup.area_id,
        "area_version": rollup.area_version,
        "revision": rollup.revision,
        "kind": kind,
    }
    if low or high:
        query["occurred_at"] = date_filter(low, high)
    projection = {"data": 1, "_id": 0}
    if kind == "segment":
        projection = {
            "data." + key: 1
            for key in (
                "segment_id",
                "street_name",
                "status",
                "length_miles",
                "covered_length_miles",
                "remaining_length_miles",
                "first_driven_at",
                "last_driven_at",
                "trip_count",
                "manually_marked",
                "coverage_fraction",
            )
        }
    documents = await read_rows(
        CoverageJournalEntry, query, projection, sort=[("order", 1)]
    )
    return [row["data"] for row in documents]


def replay(contributions, names, low, high, tz):
    """Journal credits already account for overlapping and partial intervals."""
    before = after = 0.0
    seen = set()
    rows = []
    for item in contributions:
        when = parse_timestamp(item["occurred_at"])
        if high and when >= high:
            break
        after = item["resulting_miles"]
        streets = sorted(
            {names.get(sid) or "Unnamed road" for sid in item["new_segment_ids"]}
        )
        first = sorted(set(streets) - seen - {"Unnamed road"})
        seen.update(streets)
        if low and when < low:
            before = after
            continue
        rows.append(
            {
                **item,
                **calendar_fields(when, tz),
                "street_names": streets,
                "first_time_streets": first,
            }
        )
    return before, after, rows


async def coverage_data(area_id, low, high, tz, *, include_repeats=False):
    rollup = await ensure_journal_rollup(PydanticObjectId(area_id))
    segments = await journal_rows(rollup, "segment")
    names = {s["segment_id"]: s["street_name"] for s in segments}
    contributions = await journal_rows(rollup, "contribution")
    before, after, rows = replay(contributions, names, low, high, tz)
    area = rollup.data["area"]
    total = area["driveable_length_miles"]
    # A sequential history sum and the eligible inventory sum may differ by
    # one floating-point unit even when every street is complete.
    before, after = min(before, total), min(after, total)
    if include_repeats:
        credited = {row["trip_id"] for row in rows}
        for visit in await journal_rows(rollup, "visit", low, high):
            if visit["trip_id"] in credited:
                continue
            when = parse_timestamp(visit["occurred_at"])
            rows.append(
                {
                    "trip_id": visit["trip_id"],
                    "occurred_at": visit["occurred_at"],
                    "new_miles": 0,
                    "new_segments": 0,
                    "touched_segments": 0,
                    "source": "trip",
                    "new_segment_ids": [],
                    "street_names": [],
                    "first_time_streets": [],
                    **calendar_fields(when, tz),
                }
            )
    current = await CoverageArea.get(rollup.area_id)
    if (
        current is None
        or current.area_version != rollup.area_version
        or (await ensure_journal_rollup(rollup.area_id)).revision != rollup.revision
    ):
        raise ValueError(
            "Journal changed during this read. Retry for the latest revision."
        )

    def snapshot(miles):
        return {
            "driven_miles": miles,
            "percentage": miles / total * 100 if total else None,
        }

    return {
        "area_id": area_id,
        "area_name": area["display_name"],
        "area_version": rollup.area_version,
        "journal_revision": rollup.revision,
        "journal_built_at": rollup.built_at.isoformat(),
        "journal_current": current.journal_status == "ready"
        and current.journal_revision == rollup.revision,
        "through_trip_end": rollup.through_trip_endtime.isoformat()
        if rollup.through_trip_endtime
        else None,
        "driveable_miles": total,
        "before": snapshot(before),
        "after": snapshot(after),
        "new_miles": after - before,
        "percentage_point_change": (after - before) / total * 100 if total else None,
        "method": rollup.data["methodology"],
        "window": window_info(low, high, tz.key),
    }, rows


async def history(
    area_id, start, end, timezone, trip_id, include_repeats, sort, offset, limit
):
    low, high = bounds(start, end, timezone)
    summary, rows = await coverage_data(
        area_id,
        low,
        high,
        zone(timezone),
        include_repeats=include_repeats or bool(trip_id),
    )
    if trip_id:
        rows = [row for row in rows if row["trip_id"] == trip_id]
    rows.sort(
        key=lambda row: (
            row["new_miles"] if sort == "most_miles" else 0,
            row["occurred_at"],
            row["trip_id"] or "",
        ),
        reverse=True,
    )
    return {
        **summary,
        "filtered_trip_id": trip_id,
        "scope": "Totals are for the area and window. Trip filter applies to rows. Street names include partial gains.",
        **page(rows, offset, limit, 50),
    }


def road_streaks(events, names):
    """Longest suffix of consecutive area trips without a repeated named street."""
    previous = {}
    left = 0
    times = []
    results = []
    for index, event in enumerate(events):
        times.append(event["occurred_at"])
        roads = {
            names[sid].strip().casefold()
            for sid in event["segment_ids"]
            if names.get(sid)
        }
        for road in roads:
            left = max(left, previous.get(road, -1) + 1)
            previous[road] = index
        results.append(
            {
                "trip_id": event["trip_id"],
                "start_time": times[left],
                "end_time": times[index],
                "trip_count": index - left + 1,
                "elapsed_hours": (
                    parse_timestamp(times[index]) - parse_timestamp(times[left])
                ).total_seconds()
                / 3600,
            }
        )
    return results


async def road_activity(dataset, rollup, low, high, tz):
    base = {"area_id": rollup.area_id, "area_version": rollup.area_version}
    streets = await read_rows(
        Street,
        base,
        {
            "street_name": 1,
            "segment_id": 1,
            **({"geometry": 1} if dataset == "intersections" else {}),
        },
    )
    names = {s["segment_id"]: s.get("street_name") for s in streets}
    if dataset == "road_streaks":
        events = await journal_rows(rollup, "visit", low, high)
        return road_streaks(
            sorted(events, key=lambda r: (r["occurred_at"], r["trip_id"])), names
        )
    query = {**base, "matching_version": MATCHING_VERSION}
    if low or high:
        query["driven_at"] = date_filter(low, high)
    events = await read_rows(
        CoverageDriveEvent,
        query,
        {"trip_id": 1, "driven_at": 1, "segment_intervals": 1},
        sort=[("driven_at", 1), ("_id", 1)],
    )
    # Only shared junctions with multiple named roads. Count once per trip and
    # require interval evidence reaching the node on at least two different arms.
    nodes = defaultdict(set)
    endpoints = {}
    if dataset == "intersections":
        for street in streets:
            coords = street["geometry"]["coordinates"]
            sid = street["segment_id"]
            endpoints[sid] = [tuple(coords[i][:2]) for i in (0, -1)]
            if names[sid]:
                for node in endpoints[sid]:
                    nodes[node].add(names[sid])
    rows = []
    for event in events:
        common = {
            "trip_id": str(event["trip_id"]),
            "occurred_at": event["driven_at"].isoformat(),
            **calendar_fields(event["driven_at"], tz),
        }
        arms = defaultdict(set)
        for sid, intervals in event["segment_intervals"].items():
            if dataset == "traversals":
                rows.append(
                    {**common, "segment_id": sid, "street_name": names.get(sid)}
                )
            elif sid in endpoints and intervals:
                for i, hit in enumerate(
                    (intervals[0][0] <= 0.001, intervals[-1][1] >= 0.999)
                ):
                    node = endpoints[sid][i]
                    if hit and len(nodes[node]) >= 2:
                        arms[node].add(sid)
        for node, ids in arms.items():
            if len(ids) >= 2:
                rows.append(
                    {
                        **common,
                        "intersection": " & ".join(sorted(nodes[node])),
                        "longitude": node[0],
                        "latitude": node[1],
                    }
                )
        if len(rows) > MAX_INPUT * 4:
            raise ValueError("Too many traversals. Narrow the date range.")
    return rows
