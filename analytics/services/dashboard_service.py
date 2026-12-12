"""Business logic for dashboard data aggregation and insights."""

import logging
from statistics import median
from typing import Any

from analytics.services.insight_query import (
    SHORT_TRIP_MILES,
    destination_label_expr,
    insight_query,
    measurement,
)
from analytics.services.mobility_insights_service import MobilityInsightsService
from analytics.services.trip_analytics_service import TripAnalyticsService
from core.math_utils import calculate_circular_average_hour
from db.aggregation import aggregate_to_list
from db.aggregation_utils import (
    build_mongo_tz_valid_expr,
    build_trip_duration_seconds_expr,
    build_trip_time_group_id,
    get_mongo_tz_expr,
)
from db.models import Trip

logger = logging.getLogger(__name__)


# Project away GPS and telemetry before sharing a single trip population across
# the overview, charts, destinations and records. Only summaries leave the server.
_TRIP_RECORDS = {
    "longest_trip": "distance",
    "longest_duration": "duration_seconds",
    "max_speed": "max_speed",
    "avg_speed": "avg_speed",
    "max_idle": "idle_seconds",
    "max_hard_braking": "hard_braking",
    "max_hard_accel": "hard_accel",
}


def _overview_pipeline(query: dict, *, day_log: bool) -> list[dict]:
    paired = {"$and": [{"$gt": ["$fuel", 0]}, {"$gte": ["$distance", 0]}]}
    short = {
        "$and": [{"$gte": ["$distance", 0]}, {"$lt": ["$distance", SHORT_TRIP_MILES]}]
    }
    projection = {
        "_id": 0,
        "transactionId": 1,
        "startTime": 1,
        "endTime": 1,
        "startTimeZone": get_mongo_tz_expr(),
        "local": build_trip_time_group_id(),
        "known_zone": build_mongo_tz_valid_expr(),
        "destination": destination_label_expr(),
        "origin": destination_label_expr("startLocation"),
        "isCustomPlace": 1,
        "distance": measurement("distance"),
        "duration_seconds": build_trip_duration_seconds_expr(),
        "fuel": measurement("fuelConsumed"),
        "max_speed": measurement("maxSpeed"),
        "avg_speed": measurement("avgSpeed"),
        "idle_seconds": measurement("totalIdleDuration"),
        "hard_braking": measurement("hardBrakingCounts"),
        "hard_accel": measurement("hardAccelerationCounts"),
    }
    totals = {
        "_id": None,
        "total_trips": {"$sum": 1},
        "total_distance": {"$sum": "$distance"},
        "distances": {"$push": "$distance"},
        "short_trip_count": {"$sum": {"$cond": [short, 1, 0]}},
        "short_distance": {"$sum": {"$cond": [short, "$distance", 0]}},
        "total_duration_seconds": {"$sum": "$duration_seconds"},
        "duration_count": {
            "$sum": {"$cond": [{"$gt": ["$duration_seconds", 0]}, 1, 0]}
        },
        "utc_fallback_count": {"$sum": {"$cond": ["$known_zone", 0, 1]}},
        "total_fuel_consumed": {"$sum": "$fuel"},
        "reported_fuel_count": {"$sum": {"$cond": [{"$gt": ["$fuel", 0]}, 1, 0]}},
        "fuel_consumed_for_mpg": {"$sum": {"$cond": [paired, "$fuel", 0]}},
        "fuel_distance": {"$sum": {"$cond": [paired, "$distance", 0]}},
        "fuel_trip_count": {"$sum": {"$cond": [paired, 1, 0]}},
        "max_speed": {"$max": "$max_speed"},
        "total_idle_duration": {"$sum": "$idle_seconds"},
        "longest_trip_distance": {"$max": "$distance"},
    }
    facets = {
        "totals": [{"$group": totals}],
        "destinations": [
            {"$match": {"destination": {"$ne": ""}}},
            {
                "$group": {
                    "_id": "$destination",
                    "visits": {"$sum": 1},
                    "days": {"$addToSet": "$local.date"},
                    "distance": {"$sum": "$distance"},
                    "distance_count": {
                        "$sum": {"$cond": [{"$gte": ["$distance", 0]}, 1, 0]}
                    },
                    "total_duration": {"$sum": "$duration_seconds"},
                    "last_visit": {"$max": "$endTime"},
                    "isCustomPlace": {"$max": "$isCustomPlace"},
                }
            },
            {
                "$addFields": {
                    "visit_days": {"$size": "$days"},
                    "last_start_date": {"$max": "$days"},
                }
            },
            {"$unset": "days"},
            {"$sort": {"visits": -1, "visit_days": -1, "_id": 1}},
        ],
        "starts": [
            {"$match": {"local.date": {"$ne": None}}},
            {
                "$group": {
                    "_id": "$local",
                    "totalDistance": {"$sum": "$distance"},
                    "tripCount": {"$sum": 1},
                    "distanceCount": {
                        "$sum": {"$cond": [{"$gte": ["$distance", 0]}, 1, 0]}
                    },
                    "duration": {"$sum": "$duration_seconds"},
                }
            },
        ],
    }
    for record, field in _TRIP_RECORDS.items():
        facets[record] = [
            {"$match": {field: {"$gt": 0}}},
            {"$sort": {field: -1, "startTime": -1, "transactionId": 1}},
            {"$limit": 1},
            {
                "$project": {
                    field: 1,
                    "recorded_at": "$local.date",
                    "transactionId": 1,
                    "origin": 1,
                    "destination": 1,
                }
            },
        ]
    if day_log:
        facets["day_log"] = [
            {"$sort": {"startTime": 1, "transactionId": 1}},
            {"$limit": 12},
            {
                "$project": {
                    "transactionId": 1,
                    "startTime": 1,
                    "startTimeZone": 1,
                    "origin": 1,
                    "destination": 1,
                    "distance": 1,
                    "duration_seconds": 1,
                }
            },
        ]
    return [{"$match": query}, {"$project": projection}, {"$facet": facets}]


def _format_overview(result: dict, *, include_patterns: bool) -> dict[str, Any]:
    totals = dict((result.get("totals") or [{}])[0])
    totals.pop("_id", None)
    distances = [n for n in totals.pop("distances", []) if n is not None]
    combined = {
        "total_trips": 0,
        "total_distance": 0.0,
        "total_duration_seconds": 0,
        "duration_count": 0,
        "utc_fallback_count": 0,
        "total_fuel_consumed": 0.0,
        "reported_fuel_count": 0,
        "fuel_consumed_for_mpg": 0.0,
        "fuel_distance": 0.0,
        "fuel_trip_count": 0,
        "max_speed": 0.0,
        "total_idle_duration": 0,
        "longest_trip_distance": 0.0,
        "short_trip_count": 0,
        "short_distance": 0.0,
        **totals,
        "distance_count": len(distances),
        "median_distance": median(distances) if distances else None,
        "short_trip_miles": SHORT_TRIP_MILES,
        "most_visited": {},
        "movement": {},
    }
    destinations = [
        {
            "location": dest["_id"],
            "visits": dest["visits"],
            "visit_days": dest["visit_days"],
            "last_start_date": dest.get("last_start_date"),
            "distance": dest["distance"],
            "distance_count": dest["distance_count"],
            "duration_seconds": dest["total_duration"],
            "lastVisit": dest.get("last_visit"),
            "isCustomPlace": bool(dest.get("isCustomPlace")),
        }
        for dest in result.get("destinations", [])
        if dest.get("_id")
    ]
    combined["top_destinations"] = destinations
    records = {key: result[key][0] for key in _TRIP_RECORDS if result.get(key)}
    if destinations:
        best = destinations[0]
        combined["most_visited"] = records["most_visited"] = {
            "location": best["location"],
            "count": best["visits"],
            "lastVisit": best["lastVisit"],
            "isCustomPlace": best["isCustomPlace"],
        }

    starts = result.get("starts", [])
    patterns = TripAnalyticsService.organize_patterns(starts)
    days = patterns["daily_distances"]
    if days:
        durations: dict[str, float] = {}
        for row in starts:
            date = row["_id"]["date"]
            durations[date] = durations.get(date, 0) + row["duration"]
        for key, field, metric in [
            ("max_day_distance", "distance", "distance"),
            ("max_day_trips", "count", "trips"),
        ]:
            day = max(days, key=lambda d: (d[field], d["date"]))
            if day[field] > 0:
                records[key] = {"date": day["date"], metric: day[field]}
        longest = max(durations, key=lambda d: (durations[d], d))
        if durations[longest] > 0:
            records["max_day_duration"] = {
                "date": longest,
                "duration_seconds": durations[longest],
            }
    combined["records"] = records
    if include_patterns:
        combined["patterns"] = patterns
        combined["day_log"] = result.get("day_log", [])
    return combined


class DashboardService:
    """Service class for dashboard and insights operations."""

    @staticmethod
    async def get_driving_insights(
        query: dict[str, Any],
        *,
        include_movement: bool = True,
        include_patterns: bool = False,
        day_log: bool = False,
    ) -> dict[str, Any]:
        """Read records, totals and local start times from one aggregation."""
        query = insight_query(query)
        results = await aggregate_to_list(
            Trip, _overview_pipeline(query, day_log=day_log)
        )
        combined = _format_overview(
            results[0] if results else {}, include_patterns=include_patterns
        )

        if include_movement:
            try:
                combined[
                    "movement"
                ] = await MobilityInsightsService.get_mobility_insights(
                    query,
                )
            except Exception:
                logger.exception("Failed to build movement insights payload")
                combined["movement"] = {
                    "h3_resolution": 11,
                    "sample_spacing_m": 30.0,
                    "trip_count": 0,
                    "profiled_trip_count": 0,
                    "analyzed_trip_count": 0,
                    "analysis_scope": {
                        "geometry_source": "matchedGps",
                        "street_ranking": "distinct_trips",
                        "segment_ranking": "distinct_trips",
                    },
                    "synced_trips_this_request": 0,
                    "pending_trip_sync_count": 0,
                    "metric_basis": {
                        "top_streets_primary": "distinct_trips",
                        "top_segments_primary": "distinct_trips",
                        "map_cells_intensity": "distinct_trips",
                    },
                    "hex_cells": [],
                    "top_segments": [],
                    "top_streets": [],
                    "validation": {
                        "warnings": [],
                        "errors": [],
                        "consistency": {
                            "ranked_street_count": 0,
                            "map_renderable_street_count": 0,
                            "dropped_street_count": 0,
                            "ranked_segment_count": 0,
                            "map_renderable_segment_count": 0,
                            "dropped_segment_count": 0,
                        },
                    },
                    "map_center": None,
                }

        return combined

    @staticmethod
    async def get_metrics(query: dict[str, Any]) -> dict[str, Any]:
        """
        Get trip metrics and statistics using database aggregation.

        Args:
            query: MongoDB query filter

        Returns:
            Dictionary containing trip metrics including totals, averages, and statistics
        """
        query = insight_query(query)

        start_tz_expr = get_mongo_tz_expr("startTime")

        pipeline = [
            {"$match": query},
            {
                "$addFields": {
                    "numericDistance": {
                        "$convert": {
                            "input": "$distance",
                            "to": "double",
                            "onError": None,
                            "onNull": None,
                        },
                    },
                    "numericMaxSpeed": {
                        "$convert": {
                            "input": "$maxSpeed",
                            "to": "double",
                            "onError": None,
                            "onNull": None,
                        },
                    },
                    "duration_seconds": build_trip_duration_seconds_expr(),
                    "startHourLocal": {
                        "$cond": {
                            "if": {
                                "$and": [
                                    {"$ne": ["$startTime", None]},
                                    build_mongo_tz_valid_expr("startTime"),
                                ]
                            },
                            "then": {
                                "$add": [
                                    {
                                        "$hour": {
                                            "date": "$startTime",
                                            "timezone": start_tz_expr,
                                        }
                                    },
                                    {
                                        "$divide": [
                                            {
                                                "$minute": {
                                                    "date": "$startTime",
                                                    "timezone": start_tz_expr,
                                                }
                                            },
                                            60.0,
                                        ]
                                    },
                                    {
                                        "$divide": [
                                            {
                                                "$second": {
                                                    "date": "$startTime",
                                                    "timezone": start_tz_expr,
                                                }
                                            },
                                            3600.0,
                                        ]
                                    },
                                ]
                            },
                            "else": None,
                        }
                    },
                },
            },
            {
                "$group": {
                    "_id": None,
                    "total_trips": {"$sum": 1},
                    "total_distance": {
                        "$sum": {
                            "$cond": [
                                {"$gte": ["$numericDistance", 0]},
                                "$numericDistance",
                                0.0,
                            ]
                        }
                    },
                    "distance_count": {
                        "$sum": {
                            "$cond": [
                                {"$gte": ["$numericDistance", 0]},
                                1,
                                0,
                            ]
                        }
                    },
                    "max_speed": {"$max": "$numericMaxSpeed"},
                    "total_duration_seconds": {
                        "$sum": {"$ifNull": ["$duration_seconds", 0.0]}
                    },
                    "paired_distance": {
                        "$sum": {
                            "$cond": [
                                {
                                    "$and": [
                                        {"$gte": ["$numericDistance", 0]},
                                        {"$gt": ["$duration_seconds", 0]},
                                    ]
                                },
                                "$numericDistance",
                                0.0,
                            ]
                        }
                    },
                    "paired_duration_seconds": {
                        "$sum": {
                            "$cond": [
                                {
                                    "$and": [
                                        {"$gte": ["$numericDistance", 0]},
                                        {"$gt": ["$duration_seconds", 0]},
                                    ]
                                },
                                "$duration_seconds",
                                0.0,
                            ]
                        }
                    },
                    "start_hours_local": {"$push": "$startHourLocal"},
                },
            },
            {
                "$project": {
                    "_id": 0,
                    "total_trips": 1,
                    "distance_count": 1,
                    "total_distance": {
                        "$ifNull": [
                            "$total_distance",
                            0.0,
                        ],
                    },
                    "max_speed": {
                        "$ifNull": [
                            "$max_speed",
                            0.0,
                        ],
                    },
                    "total_duration_seconds": {
                        "$ifNull": [
                            "$total_duration_seconds",
                            0.0,
                        ],
                    },
                    "start_hours_local": {
                        "$ifNull": [
                            "$start_hours_local",
                            [],
                        ],
                    },
                    "avg_distance": {
                        "$cond": {
                            "if": {
                                "$gt": [
                                    "$distance_count",
                                    0,
                                ],
                            },
                            "then": {
                                "$divide": [
                                    "$total_distance",
                                    "$distance_count",
                                ],
                            },
                            "else": 0.0,
                        },
                    },
                    "avg_speed": {
                        "$cond": {
                            "if": {
                                "$gt": [
                                    "$paired_duration_seconds",
                                    0,
                                ],
                            },
                            "then": {
                                "$divide": [
                                    "$paired_distance",
                                    {
                                        "$divide": [
                                            "$paired_duration_seconds",
                                            3600.0,
                                        ],
                                    },
                                ],
                            },
                            "else": 0.0,
                        },
                    },
                },
            },
        ]

        results = await aggregate_to_list(Trip, pipeline)

        if not results:
            return {
                "total_trips": 0,
                "total_distance": "0.00",
                "avg_distance": "0.00",
                "avg_start_time": "--:--",
                "total_driving_time": "0:00",
                "avg_speed": "0.00",
                "max_speed": "0.00",
            }

        metrics = results[0]
        total_trips = metrics.get("total_trips", 0)

        # Each value is already the trip's local wall-clock time. Circular
        # averaging keeps late-night starts adjacent to early-morning starts.
        start_hours_local = [
            float(value)
            for value in metrics.get("start_hours_local", [])
            if isinstance(value, int | float)
        ]
        avg_start_time_str = "--:--"
        if start_hours_local:
            avg_local_hour = calculate_circular_average_hour(start_hours_local)
            if avg_local_hour is not None:
                total_minutes = round(avg_local_hour * 60) % (24 * 60)
                local_hour = total_minutes // 60
                local_minute = total_minutes % 60

                am_pm = "AM" if local_hour < 12 else "PM"
                display_hour = local_hour % 12
                if display_hour == 0:
                    display_hour = 12

                avg_start_time_str = f"{display_hour:02d}:{local_minute:02d} {am_pm}"

        # Total drive time across every trip in the filtered range.
        total_duration_seconds = metrics.get("total_duration_seconds", 0.0)
        total_driving_h = int(total_duration_seconds // 3600)
        total_driving_m = int((total_duration_seconds % 3600) // 60)
        total_driving_time_str = f"{total_driving_h}:{total_driving_m:02d}"

        return {
            "total_trips": total_trips,
            "total_distance": f"{round(metrics.get('total_distance', 0.0), 2)}",
            "avg_distance": f"{round(metrics.get('avg_distance', 0.0), 2)}",
            "avg_start_time": avg_start_time_str,
            "total_driving_time": total_driving_time_str,
            "avg_speed": f"{round(metrics.get('avg_speed', 0.0), 2)}",
            "max_speed": f"{round(metrics.get('max_speed', 0.0), 2)}",
            "total_duration_seconds": round(
                metrics.get("total_duration_seconds", 0.0),
                0,
            ),
        }
