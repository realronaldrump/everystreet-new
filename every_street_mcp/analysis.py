"""Relational analytics over bounded, explicitly public datasets.

Input is a typed plan, never database expressions, pipelines or field paths.
All joins are many-to-one, so a join cannot silently multiply a metric.
"""

from __future__ import annotations

import asyncio
import math
import operator
from collections import defaultdict
from statistics import median
from typing import Annotated, Literal

from beanie import PydanticObjectId
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from db.models import Place
from street_coverage.journal import ensure_journal_rollup

from .coverage import (
    NO_TRAVERSALS,
    coverage_data,
    journal_rows,
    road_activity,
    traversal_stats,
)
from .records import fillup_rows, fleet, page, read_rows, route_rows, trip_rows
from .regions import region_list, region_trips
from .stops import stop_rows
from .windows import bounds, window_info, zone

Dataset = Literal[
    "trips",
    "visits",
    "routes",
    "places",
    "vehicles",
    "fillups",
    "credits",
    "segments",
    "traversals",
    "intersections",
    "road_streaks",
    "counties",
    "cities",
    "county_trips",
    "city_trips",
]
Relation = Literal[
    "trip", "departure_trip", "vehicle", "route", "origin", "destination", "place"
]
Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")]
Scalar = Annotated[str, Field(max_length=300)] | FiniteFloat | bool | None


class PlanModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Filter(PlanModel):
    field: Name
    op: Literal[
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "contains",
        "starts_with",
        "in",
        "not_in",
        "is_null",
    ]
    value: Scalar | Annotated[list[Scalar], Field(max_length=100)] = None


class Metric(PlanModel):
    op: Literal[
        "count", "count_distinct", "sum", "avg", "min", "max", "median", "stddev"
    ]
    field: Name | None = None
    alias: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")


class Sort(PlanModel):
    field: Name
    descending: bool = False


class Query(PlanModel):
    """Filters are ANDed. any_of adds an OR group. having filters aggregated rows."""

    joins: list[Relation] = Field(default_factory=list, max_length=6)
    filters: list[Filter] = Field(default_factory=list, max_length=20)
    any_of: list[Filter] = Field(default_factory=list, max_length=12)
    group_by: list[Name] = Field(default_factory=list, max_length=6)
    metrics: list[Metric] = Field(default_factory=list, max_length=12)
    having: list[Filter] = Field(default_factory=list, max_length=10)
    sort: list[Sort] = Field(default_factory=list, max_length=5)
    select: list[Name] = Field(default_factory=list, max_length=30)


def matches(row, f):
    actual, value = row.get(f.field), f.value
    if f.op == "is_null":
        return (actual is None) == (value is not False)
    if f.op in {"in", "not_in"}:
        if not isinstance(value, list):
            raise ValueError("in and not_in require a list")
        return (actual in value) == (f.op == "in")
    if f.op in {"contains", "starts_with"}:
        if isinstance(actual, list) and f.op == "contains":
            return value in actual
        if not isinstance(value, str):
            raise ValueError("Use a string for text comparisons")
        if not isinstance(actual, str):
            return False
        text, term = actual.casefold(), value.casefold()
        return term in text if f.op == "contains" else text.startswith(term)
    if f.op == "eq":
        return actual == value
    if f.op == "ne":
        return actual != value
    if actual is None or value is None:
        return False
    return {
        "gt": operator.gt,
        "gte": operator.ge,
        "lt": operator.lt,
        "lte": operator.le,
    }[f.op](actual, value)


def aggregate(group, metric):
    values = (
        [r[metric.field] for r in group if r.get(metric.field) is not None]
        if metric.field
        else []
    )
    if metric.op == "count":
        return len(values) if metric.field else len(group)
    if not metric.field:
        raise ValueError("A field is required for this aggregation")
    if metric.op == "count_distinct":
        return len(set(values))
    if not values:
        return None
    if metric.op in ("min", "max"):
        return (min if metric.op == "min" else max)(values)
    if not all(isinstance(v, int | float) and math.isfinite(v) for v in values):
        raise ValueError(f"{metric.field} must contain finite numbers")
    if metric.op == "sum":
        return math.fsum(values)
    if metric.op == "median":
        return median(values)
    mean = math.fsum(values) / len(values)
    if metric.op == "avg":
        return mean
    return math.sqrt(math.fsum((v - mean) ** 2 for v in values) / len(values))


def validate_fields(fields, available):
    unknown = set(fields) - available
    if unknown:
        raise ValueError(
            f"Unknown fields {sorted(unknown)}. Available fields are {sorted(available)}"
        )


def execute(rows, plan, offset, limit):
    fields = {field for row in rows for field in row}
    if not rows:
        return {
            "source_rows": 0,
            "matched_rows": 0,
            "fields": [],
            "rows": [],
            "total": 0,
            "next_offset": None,
        }
    validate_fields(
        [
            *(f.field for f in plan.filters + plan.any_of),
            *plan.group_by,
            *(m.field for m in plan.metrics if m.field),
        ],
        fields,
    )
    matched = [
        r
        for r in rows
        if all(matches(r, f) for f in plan.filters)
        and (not plan.any_of or any(matches(r, f) for f in plan.any_of))
    ]
    output = matched
    available = fields
    if plan.metrics or plan.group_by:
        available = set(plan.group_by) | {m.alias for m in plan.metrics}
        if len(available) != len(plan.group_by) + len(plan.metrics):
            raise ValueError("Use unique group fields and metric aliases")
        groups = defaultdict(list)
        if not plan.group_by:
            groups[()] = matched
        else:
            for row in matched:
                groups[tuple(row.get(k) for k in plan.group_by)].append(row)
        output = [
            {
                **dict(zip(plan.group_by, keys, strict=True)),
                **{m.alias: aggregate(group, m) for m in plan.metrics},
            }
            for keys, group in groups.items()
        ]
    validate_fields(
        [*(f.field for f in plan.having), *(s.field for s in plan.sort), *plan.select],
        available,
    )
    if plan.having:
        output = [r for r in output if all(matches(r, f) for f in plan.having)]
    for sort in reversed(plan.sort):
        present = [r for r in output if r.get(sort.field) is not None]
        present.sort(key=lambda r: r[sort.field], reverse=sort.descending)
        output = present + [r for r in output if r.get(sort.field) is None]
    result = page(output, offset, limit)
    if plan.select:
        result["rows"] = [
            {k: row.get(k) for k in plan.select} for row in result["rows"]
        ]
    return {
        "fields": sorted(fields),
        "source_rows": len(rows),
        "matched_rows": len(matched),
        **result,
    }


async def places():
    data = await read_rows(Place, {}, {"name": 1, "address": 1, "category": 1})
    return [
        {
            "id": str(p["_id"]),
            "name": p.get("name"),
            "address": p.get("address"),
            "category": p.get("category"),
        }
        for p in data
    ]


async def load(dataset, area_id, region_id, low, high, tz):
    context = {}
    if dataset == "trips":
        rows = await trip_rows(tz, low, high)
    elif dataset == "visits":
        rows = await stop_rows(tz, low, high)
        context["method"] = (
            "Arrival date, next same-vehicle departure, saved place or 100 m proximity."
        )
    elif dataset == "fillups":
        rows = await fillup_rows(tz, low, high)
    elif dataset in (
        "credits",
        "traversals",
        "intersections",
        "road_streaks",
        "segments",
    ):
        if not area_id:
            raise ValueError("Supply area_id from list_coverage_areas")
        rollup = await ensure_journal_rollup(PydanticObjectId(area_id))
        context.update(
            area_id=area_id,
            area_version=rollup.area_version,
            journal_revision=rollup.revision,
        )
        if dataset == "credits":
            context, rows = await coverage_data(
                area_id, low, high, tz, include_repeats=True
            )
        elif dataset == "segments":
            if low or high:
                raise ValueError(
                    "Segments describe current state. Use traversals for time windows."
                )
            rows = await journal_rows(rollup, "segment")
            stats = await traversal_stats(rollup.area_id, rollup.area_version)
            for row in rows:
                row.update(stats.get(row["segment_id"], NO_TRAVERSALS))
        else:
            rows = await road_activity(dataset, rollup, low, high, tz)
            context["method"] = {
                "intersections": "Estimated once per trip where at least two traversed arms reach a shared junction of named roads.",
                "traversals": "One row per matched segment per trip, including partial traversals.",
                "road_streaks": "Longest suffix ending at each area trip without repeating a named street on another area trip. Unnamed roads excluded.",
            }[dataset]
    elif low or high:
        raise ValueError(
            "This dataset uses snapshot data. Filter its date fields directly."
        )
    elif dataset == "vehicles":
        rows = list((await fleet()).values())
    elif dataset == "places":
        rows = await places()
    elif dataset == "routes":
        rows = await route_rows()
    else:
        level = "county" if dataset in ("counties", "county_trips") else "city"
        if dataset.endswith("_trips") and not region_id:
            raise ValueError("Supply a region_id from explore_geography")
        rows, geometry, updated = await region_list(level, region_id)
        context.update(cache_updated_at=updated, region_id=region_id)
        if dataset.endswith("_trips"):
            if not geometry:
                raise ValueError("Region not found")
            rows = await region_trips(geometry)
    return rows, context


async def relate(rows, joins, tz):
    unmatched = {}
    for relation in dict.fromkeys(joins):
        if not rows:
            break
        key = {
            "trip": "trip_id",
            "departure_trip": "departure_trip_id",
            "route": "recurring_route_id",
            "vehicle": "vehicle_id",
            "origin": "start_place_id",
            "destination": "destination_place_id",
            "place": "place_id",
        }[relation]
        if key not in rows[0]:
            key = "trip." + key
        if key not in rows[0]:
            raise ValueError(
                f"No {relation} relationship here. Join trip first when needed."
            )
        if relation in ("trip", "departure_trip"):
            source = await trip_rows(tz)
        elif relation == "vehicle":
            source = list((await fleet()).values())
        elif relation == "route":
            source = await route_rows()
        else:
            source = await places()
        source_id = "vehicle_id" if relation == "vehicle" else "id"
        lookup = {row[source_id]: row for row in source}
        names = {field for item in source for field in item}
        if len(rows) * (len(rows[0]) + len(names)) > 6000000:
            raise ValueError("Narrow the date window for these joins")
        prefixed = {key: relation + "." + key for key in names}
        unmatched[relation] = sum(
            row.get(key) is not None and row[key] not in lookup for row in rows
        )
        for row in rows:
            target = lookup.get(row.get(key), {})
            row.update({name: target.get(field) for field, name in prefixed.items()})
            if relation == "route":
                prefix = "trip." if key.startswith("trip.") else ""
                for metric, baseline in (
                    ("distance_miles", "distance_miles_median"),
                    ("duration_seconds", "duration_sec_median"),
                ):
                    observed, typical = row.get(prefix + metric), target.get(baseline)
                    row["excess_" + metric] = (
                        observed - typical
                        if isinstance(observed, int | float)
                        and isinstance(typical, int | float)
                        else None
                    )
    return unmatched


async def query_data(
    dataset, plan, area_id, region_id, start, end, timezone, offset, limit
):
    low, high = bounds(start, end, timezone)
    tz = zone(timezone)
    rows, context = await load(dataset, area_id, region_id, low, high, tz)
    unmatched = await relate(rows, plan.joins, tz)
    if unmatched:
        context["unmatched_references"] = unmatched
        context["join_policy"] = (
            "All source rows retained. Joined trips exclude invalid and inactive records. Joined routes are active templates."
        )
    try:
        result = await asyncio.to_thread(execute, rows, plan, offset, limit)
    except (TypeError, OverflowError) as exc:
        raise ValueError(
            "Use comparable scalar fields and values for grouping, sorting and comparisons"
        ) from exc
    return {
        "dataset": dataset,
        "window": window_info(low, high, timezone),
        **context,
        **result,
    }
