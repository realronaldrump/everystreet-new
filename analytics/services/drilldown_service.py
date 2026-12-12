"""Business logic for drill-down trip lists used by the insights UI."""

import logging
from typing import Any, ClassVar

from analytics.services.insight_query import (
    destination_label_expr,
    insight_query,
    measured_trips,
    measurement,
)
from db.aggregation import aggregate_to_list
from db.aggregation_utils import (
    build_trip_duration_fields_stage,
    build_trip_numeric_fields_stage,
    get_mongo_tz_expr,
)
from db.models import Trip

logger = logging.getLogger(__name__)


class DrilldownService:
    """Service class for insight drill-down trip lists."""

    SUPPORTED_KINDS: ClassVar[frozenset[str]] = frozenset(
        {
            "trips",
            "distance",
            "duration",
            "fuel",
            "mpg",
            "short",
            "top_speed",
            "avg_speed",
            "idle_time",
            "hard_braking",
        },
    )

    SORT_BY_KIND: ClassVar[dict[str, dict[str, int]]] = {
        "trips": {"startTime": -1},
        "distance": {"numericDistance": -1, "startTime": -1},
        "duration": {"duration_seconds": -1, "startTime": -1},
        "fuel": {"fuelConsumedValue": -1, "startTime": -1},
        "mpg": {"fuelConsumedValue": -1, "startTime": -1},
        "short": {"startTime": -1},
        "top_speed": {"numericMaxSpeed": -1, "startTime": -1},
        "avg_speed": {"avgSpeedValue": -1, "startTime": -1},
        "idle_time": {"idleSeconds": -1, "startTime": -1},
        "hard_braking": {"hardBrakingVal": -1, "startTime": -1},
    }

    @staticmethod
    async def get_drilldown_trips(
        query: dict[str, Any],
        kind: str,
        limit: int = 100,
        destination: str | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """
        Get a list of trips for a drill-down modal.

        The base `query` is typically produced by
        `TripQuerySpec.to_mongo_query()` and may include an `$expr` for
        date filters (start_date/end_date).
        """
        query = insight_query(query)
        if kind not in DrilldownService.SUPPORTED_KINDS:
            msg = f"Unsupported drilldown kind: {kind}"
            raise ValueError(msg)

        limit = max(1, min(int(limit or 100), 500))

        sort_spec = {**DrilldownService.SORT_BY_KIND[kind], "transactionId": 1}
        match_query = dict(query)
        if destination is not None:
            match_query["$expr"] = {
                "$and": [
                    match_query.get("$expr", {"$literal": True}),
                    {"$eq": [destination_label_expr(), {"$literal": destination}]},
                ]
            }

        numeric = build_trip_numeric_fields_stage()
        numeric["$addFields"].update(
            numericDistance=measurement("distance"),
            fuelConsumedValue=measurement("fuelConsumed"),
        )
        filters = measured_trips(kind)
        pipeline = [
            {"$match": match_query},
            numeric,
            build_trip_duration_fields_stage(include_day_key=False),
            *([{"$match": filters}] if filters else []),
            {"$sort": sort_spec},
            {"$skip": max(0, offset)},
            {"$limit": limit},
            {
                "$project": {
                    "_id": 0,
                    "transactionId": 1,
                    "startTime": 1,
                    "endTime": 1,
                    "duration": "$duration_seconds",
                    "distance": "$numericDistance",
                    "startLocation": destination_label_expr("startLocation"),
                    "destination": destination_label_expr(),
                    "maxSpeed": 1,
                    "avgSpeed": 1,
                    "hardBrakingCounts": 1,
                    "hardAccelerationCounts": 1,
                    "totalIdleDuration": "$totalIdleDuration",
                    "fuelConsumed": "$fuelConsumedValue",
                    "timeZone": 1,
                    "startTimeZone": get_mongo_tz_expr(),
                },
            },
        ]

        return await aggregate_to_list(Trip, pipeline)
