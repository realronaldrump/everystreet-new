"""Business logic for time-based analytics and filtering."""

import logging
from typing import Any

from analytics.services.insight_query import (
    destination_label_expr,
    insight_query,
    measurement,
)
from db.aggregation import aggregate_to_list
from db.aggregation_utils import (
    build_time_period_expr,
    build_trip_duration_fields_stage,
    get_mongo_tz_expr,
)
from db.models import Trip

logger = logging.getLogger(__name__)


class TimeAnalyticsService:
    """Service class for time-based analytics operations."""

    @staticmethod
    async def get_time_period_trips(
        query: dict[str, Any],
        time_type: str,
        time_value: int,
        day_value: int | None = None,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """
        Get trips for a specific time period (hour or day of week).

        Args:
            query: MongoDB query filter
            time_type: Type of time filter ('hour', 'day', or 'cell')
            time_value: Hour (0-23), day of week (0-6), or hour for 'cell'
            day_value: Day of week (0-6) for 'cell'

        Returns:
            List of trip documents matching the time criteria

        Raises:
            ValueError: If time_type is invalid
        """
        query = insight_query(query)
        if time_type in {"hour", "cell"} and not 0 <= time_value <= 23:
            raise ValueError("Hour must be between 0 and 23")
        if time_type == "day" and not 0 <= time_value <= 6:
            raise ValueError("Day must be between 0 and 6")
        if time_type == "cell" and day_value is not None and not 0 <= day_value <= 6:
            raise ValueError("Day must be between 0 and 6")
        tz_expr = get_mongo_tz_expr()

        # Add time-specific filter to query
        if time_type == "hour":
            query["$expr"] = {
                "$and": [
                    query.get("$expr", {"$literal": True}),
                    build_time_period_expr(
                        time_type="hour",
                        time_value=time_value,
                        date_field="startTime",
                        tz_expr=tz_expr,
                    ),
                ],
            }
        elif time_type == "day":
            query["$expr"] = {
                "$and": [
                    query.get("$expr", {"$literal": True}),
                    build_time_period_expr(
                        time_type="day",
                        time_value=time_value,
                        date_field="startTime",
                        tz_expr=tz_expr,
                    ),
                ],
            }
        elif time_type == "cell":
            if day_value is None:
                msg = "day_value is required when time_type is 'cell'"
                raise ValueError(msg)
            query["$expr"] = {
                "$and": [
                    query.get("$expr", {"$literal": True}),
                    build_time_period_expr(
                        time_type="hour",
                        time_value=time_value,
                        date_field="startTime",
                        tz_expr=tz_expr,
                    ),
                    build_time_period_expr(
                        time_type="day",
                        time_value=day_value,
                        date_field="startTime",
                        tz_expr=tz_expr,
                    ),
                ],
            }
        else:
            msg = "time_type must be 'hour', 'day', or 'cell'"
            raise ValueError(msg)

        pipeline = [
            {"$match": query},
            build_trip_duration_fields_stage(tz_expr, include_day_key=False),
            {
                "$project": {
                    "_id": 0,
                    "transactionId": 1,
                    "startTime": 1,
                    "endTime": 1,
                    "duration": "$duration_seconds",
                    "distance": measurement("distance"),
                    "startLocation": destination_label_expr("startLocation"),
                    "destination": destination_label_expr(),
                    "maxSpeed": 1,
                    "totalIdleDuration": "$totalIdleDuration",
                    "fuelConsumed": 1,
                    "timeZone": 1,
                    "startTimeZone": get_mongo_tz_expr(),
                },
            },
            {"$sort": {"startTime": -1, "transactionId": 1}},
            {"$skip": max(0, offset)},
            {"$limit": max(1, min(limit, 500))},
        ]

        return await aggregate_to_list(Trip, pipeline)
