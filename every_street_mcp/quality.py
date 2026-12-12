"""Processing freshness without job arguments, stack traces or private identifiers."""

from datetime import UTC, datetime, timedelta

from core.date_utils import parse_timestamp
from db.aggregation import aggregate_to_list
from db.models import (
    CityVisitedCache,
    CountyVisitedCache,
    CoverageArea,
    Job,
    RecurringRoute,
    TaskConfig,
    TaskHistory,
    Trip,
)
from geo_coverage.services.geo_coverage_service import (
    GEO_COVERAGE_JOB_TYPE,
    _is_geo_recalc_job_stale,
)
from recurring_routes.services.service import active_route_build
from tasks.registry import TASK_DEFINITIONS

from .records import read_rows
from .windows import HISTORY

PROCESSORS = (
    "periodic_fetch_trips",
    "validate_trips",
    "remap_unmatched_trips",
    "update_coverage_for_new_trips",
    "build_recurring_routes",
    "sync_mobility_profiles",
    "sync_geo_coverage",
    "monitor_map_data_jobs",
)


def stamp(value):
    return parse_timestamp(value).isoformat() if value else None


def task_status(task, config, disabled, now):
    settings = config.get("config") or {}
    success = parse_timestamp(settings.get("last_success_time"))
    interval = config.get("interval_minutes")
    if disabled or not config.get("enabled") or not interval:
        status = "disabled" if config else "not_configured"
    elif settings.get("last_error"):
        status = "failed"
    elif not success:
        status = "never_succeeded"
    elif now - success > timedelta(minutes=interval + max(5, interval * 0.25)):
        status = "overdue"
    else:
        status = "current"
    return {
        "task": task,
        "name": TASK_DEFINITIONS[task]["display_name"],
        "status": status,
        "interval_minutes": interval,
        "last_success": stamp(success),
        "last_finished": stamp(settings.get("last_finished_at")),
    }


async def quality_report():
    now = datetime.now(UTC)
    configs = {
        row["task_id"]: row
        for row in await read_rows(
            TaskConfig,
            {"task_id": {"$in": [*PROCESSORS, "__global__"]}},
            dict.fromkeys(
                [
                    "task_id",
                    "enabled",
                    "interval_minutes",
                    "config.disabled",
                    "config.last_success_time",
                    "config.last_error",
                    "config.last_finished_at",
                ],
                1,
            ),
        )
    }
    disabled = configs.get("__global__", {}).get("config", {}).get("disabled")
    tasks = [task_status(t, configs.get(t, {}), disabled, now) for t in PROCESSORS]

    active = await active_route_build()
    if active:
        task = next(row for row in tasks if row["task"] == "build_recurring_routes")
        task.update(
            status="running",
            stage=active.stage,
            progress=active.progress,
            started_at=stamp(active.started_at or active.created_at),
        )

    regional = (
        await Job.find({"job_type": GEO_COVERAGE_JOB_TYPE})
        .sort("-created_at")
        .first_or_none()
    )
    if regional:
        task = next(row for row in tasks if row["task"] == "sync_geo_coverage")
        if _is_geo_recalc_job_stale(regional, now=now):
            task.update(status="stalled")
        elif regional.status in ("running", "pending", "failed"):
            task.update(status=regional.status)
        task.update(
            last_job_status=regional.status,
            progress=regional.progress,
            last_progress_at=stamp(regional.updated_at),
        )

    def count_if(condition):
        return {"$sum": {"$cond": [condition, 1, 0]}}

    rows = await aggregate_to_list(
        Trip,
        [
            {"$match": HISTORY},
            {
                "$group": {
                    "_id": None,
                    "trips": {"$sum": 1},
                    "latest_trip": {"$max": "$startTime"},
                    "latest_import": {"$max": "$saved_at"},
                    "latest_matched": {"$max": "$matched_at"},
                    "latest_mobility": {"$max": "$mobility_synced_at"},
                    "latest_validation": {"$max": "$validated_at"},
                    "latest_route_assignment": {
                        "$max": {"$cond": ["$recurringRouteId", "$startTime", None]}
                    },
                    "missing_route_id": count_if({"$not": ["$recurringRouteId"]}),
                    "unassigned_with_line_geometry": count_if(
                        {
                            "$and": [
                                {"$not": ["$recurringRouteId"]},
                                {
                                    "$or": [
                                        {
                                            "$in": [
                                                f"${field}.type",
                                                ["LineString", "MultiLineString"],
                                            ]
                                        }
                                        for field in ("gps", "matchedGps")
                                    ]
                                },
                            ]
                        }
                    ),
                    "never_processed_by_route_builder": count_if(
                        {"$not": ["$recurringRouteBuildId"]}
                    ),
                    "with_samples": count_if(
                        {"$gt": [{"$size": {"$ifNull": ["$coordinates", []]}}, 0]}
                    ),
                    "match_errors": count_if(
                        {
                            "$regexMatch": {
                                "input": {"$ifNull": ["$matchStatus", ""]},
                                "regex": "^error:",
                            }
                        }
                    ),
                    "coverage_pending": count_if(
                        {
                            "$in": [
                                "$coverage_status",
                                ["pending", "processing", "failed", "retry"],
                            ]
                        }
                    ),
                    "missing_destination": count_if(
                        {
                            "$not": [
                                {
                                    "$or": [
                                        "$destinationPlaceName",
                                        "$destinationPlaceId",
                                        "$destination.formatted_address",
                                        "$destination.formattedAddress",
                                        "$destination.name",
                                        {"$eq": [{"$type": "$destination"}, "string"]},
                                    ]
                                }
                            ]
                        }
                    ),
                }
            },
        ],
        maxTimeMS=10000,
    )
    data = rows[0] if rows else {"trips": 0}
    data.pop("_id", None)
    latest = data.get("latest_route_assignment")
    pending = {**HISTORY, "recurringRouteId": None}
    if latest:
        pending["startTime"] = {"$gt": latest}
    data[
        "unassigned_since_last_assignment"
    ] = await Trip.get_pymongo_collection().count_documents(pending, maxTimeMS=5000)
    last_build = await TaskHistory.get_pymongo_collection().find_one(
        {
            "task_id": "build_recurring_routes",
            "status": "COMPLETED",
            "result.status": "success",
        },
        {"end_time": 1},
        sort=[("timestamp", -1)],
    )
    route = await RecurringRoute.get_pymongo_collection().find_one(
        {"is_active": True}, {"updated_at": 1}, sort=[("updated_at", -1)]
    )
    data["last_route_build_success"] = (
        stamp(last_build.get("end_time")) if last_build else None
    )
    data["latest_route_template_update"] = (
        stamp(route.get("updated_at")) if route else None
    )
    for k, v in data.items():
        if isinstance(v, datetime):
            data[k] = stamp(v)
    areas = await read_rows(
        CoverageArea,
        Job,
        {},
        {
            "journal_built_at": 1,
            "journal_status": 1,
            "display_name": 1,
            "last_coverage_trip_at": 1,
        },
    )
    journals = [
        {
            "area": a["display_name"],
            "status": a.get("journal_status"),
            "last_built": stamp(a.get("journal_built_at")),
            "latest_trip": stamp(a.get("last_coverage_trip_at")),
        }
        for a in areas
    ]
    caches = {}
    for label, model, field in (
        ("county", CountyVisitedCache, "counties"),
        ("city", CityVisitedCache, "cities"),
    ):
        cache = await model.get_pymongo_collection().find_one(
            {}, {"updated_at": 1, "trips_analyzed": 1, field: 1}
        )
        caches[label] = {
            "last_built": stamp(cache.get("updated_at")) if cache else None,
            "trips_analyzed": cache.get("trips_analyzed") if cache else None,
            "has_trip_metrics": bool(
                cache and all("tripCount" in v for v in cache[field].values())
            ),
        }
    warnings = [
        f"{t['task']} {t['status']}"
        for t in tasks
        if t["status"] not in ("current", "running")
    ]
    if data["unassigned_since_last_assignment"]:
        warnings.append(
            "Latest trips lack route assignments. Check route build time and usable geometry."
        )
    elif data.get("unassigned_with_line_geometry"):
        warnings.append("Some line tracks have no route assignment.")
    if data["trips"] and not data["with_samples"]:
        warnings.append("No timestamped historical GPS observations are stored.")
    if data.get("match_errors"):
        warnings.append("Some historical trips have map-matching errors.")
    if any(a["status"] != "ready" for a in journals):
        warnings.append("Some coverage journals are pending or unavailable.")
    if not all(c["has_trip_metrics"] for c in caches.values()):
        warnings.append("Region metrics await a successful geographic sync.")
    return {
        "as_of": now.isoformat(),
        "ok": not warnings,
        "warnings": warnings,
        "tasks": tasks,
        "data": data,
        "journals": journals,
        "geographic_caches": caches,
        "method": "Last success is the scheduler check, including unchanged inputs. Actual build times and output gaps are separate. A missing route ID alone can mean insufficient geometry.",
    }
