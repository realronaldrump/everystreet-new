"""Business logic for trip querying and filtering."""

import logging
import re
from typing import Any

from beanie.operators import In

from core.date_utils import parse_timestamp
from core.trip_query_spec import TripQuerySpec
from core.trip_source_policy import enforce_bouncie_source
from db.aggregation import aggregate_to_list
from db.aggregation_utils import (
    build_numeric_sort_field_stage,
    build_trip_duration_fields_stage,
)
from db.models import Trip, Vehicle
from trips.presentation import (
    build_trip_preview_path,
    count_line_points,
    extract_trip_preview_geometry,
)
from trips.serialization import TripSerializer
from trips.services.trip_cost_service import TripCostService

logger = logging.getLogger(__name__)


def _normalize_identifier(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    cleaned = str(value).strip()
    return cleaned or None


def _location_label(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("formatted_address")
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return None
    return cleaned


def _vehicle_recency_score(vehicle: dict[str, Any]) -> float:
    for field in ("updated_at", "last_synced_at", "created_at"):
        dt = parse_timestamp(vehicle.get(field))
        if dt is not None:
            return float(dt.timestamp())
    return 0.0


def _vehicle_priority(vehicle: dict[str, Any]) -> tuple[int, float]:
    active = 1 if bool(vehicle.get("is_active")) else 0
    return (active, _vehicle_recency_score(vehicle))


def _is_preferred_vehicle_candidate(
    candidate: dict[str, Any],
    current: dict[str, Any],
) -> bool:
    return _vehicle_priority(candidate) > _vehicle_priority(current)


def _select_vehicle_for_trip(
    *,
    vin: Any,
    imei: Any,
    vehicle_by_vin: dict[str, dict[str, Any]],
    vehicle_by_imei: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    vin_key = _normalize_identifier(vin)
    imei_key = _normalize_identifier(imei)

    vehicle_from_imei = vehicle_by_imei.get(imei_key) if imei_key else None
    vehicle_from_vin = vehicle_by_vin.get(vin_key) if vin_key else None

    if vehicle_from_imei and vehicle_from_vin:
        vin_vehicle_imei = _normalize_identifier(vehicle_from_vin.get("imei"))
        if imei_key and vin_vehicle_imei == imei_key:
            return vehicle_from_vin
        return vehicle_from_imei

    return vehicle_from_imei or vehicle_from_vin


class TripQueryService:
    """Service class for trip querying and filtering operations."""

    @staticmethod
    async def get_recent_trips(
        limit: int = 5,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        imei: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent visible Historical Trips for the landing page."""
        query = TripQuerySpec(
            start_date=start_date,
            end_date=end_date,
            imei=imei,
        ).to_mongo_query(enforce_source=True)
        trips = await Trip.find(query).sort(-Trip.endTime).limit(limit).to_list()

        recent_trips: list[dict[str, Any]] = []
        for trip in trips:
            trip_dict = TripSerializer.to_trip_dict(trip)
            normalized = TripSerializer.to_dict(trip_dict)
            recent_trips.append(
                {
                    "transactionId": normalized.get("transactionId"),
                    "source": normalized.get("source"),
                    "startTime": normalized.get("startTime"),
                    "startTimeZone": normalized.get("startTimeZone"),
                    "endTime": normalized.get("endTime"),
                    "distance": normalized.get("distance"),
                    "startLocation": normalized.get("startLocation"),
                    "destination": normalized.get("destination"),
                    "destinationGeoPoint": trip_dict.get("destinationGeoPoint"),
                    "maxSpeed": normalized.get("maxSpeed"),
                }
            )

        return recent_trips

    @staticmethod
    async def get_trips_datatable(
        draw: int,
        start: int,
        length: int,
        search_value: str,
        order: list,
        columns: list,
        filters: dict,
        start_date: str | None,
        end_date: str | None,
        price_map: dict,
    ) -> dict[str, Any]:
        """
        Get trips data formatted for DataTables server-side processing.

        Args:
            draw: DataTables draw counter
            start: Starting record index
            length: Number of records to return
            search_value: Global search value
            order: Sort order specification
            columns: Column definitions
            filters: Additional filters
            start_date: Optional start date filter
            end_date: Optional end date filter
            price_map: Gas price map for cost calculation

        Returns:
            DataTables formatted response
        """
        start = max(0, start)
        length = max(0, min(length, 500))  # prevent unbounded queries
        if not isinstance(columns, list):
            columns = []

        spec = TripQuerySpec(
            start_date=start_date,
            end_date=end_date,
            imei=filters.get("imei"),
            include_inactive=True,
        )
        base_query = TripQuerySpec(include_inactive=True).to_mongo_query(
            enforce_source=True
        )
        query = spec.to_mongo_query(enforce_source=True)

        def _parse_number(value):
            if value is None or value == "":
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        # Numeric filters
        def _apply_range(field: str, min_val, max_val) -> None:
            if min_val is None and max_val is None:
                return
            range_query = {}
            if min_val is not None:
                range_query["$gte"] = min_val
            if max_val is not None:
                range_query["$lte"] = max_val
            if range_query:
                query[field] = range_query

        _apply_range(
            "distance",
            _parse_number(filters.get("distance_min")),
            _parse_number(filters.get("distance_max")),
        )
        _apply_range(
            "maxSpeed",
            _parse_number(filters.get("speed_min")),
            _parse_number(filters.get("speed_max")),
        )
        _apply_range(
            "fuelConsumed",
            _parse_number(filters.get("fuel_min")),
            _parse_number(filters.get("fuel_max")),
        )

        # Presence filters
        if filters.get("has_fuel"):
            existing = query.get("fuelConsumed") or {}
            if not isinstance(existing, dict):
                existing = {}
            existing["$gt"] = 0
            query["fuelConsumed"] = existing

        search_text = str(search_value or "").strip()
        if search_text:
            search_regex = {"$regex": re.escape(search_text), "$options": "i"}
            query["$or"] = [
                {"transactionId": search_regex},
                {"imei": search_regex},
                {"startLocation.formatted_address": search_regex},
                {"destination.formatted_address": search_regex},
            ]

        # Optimize count queries: skip second count when no extra filters applied
        if query == base_query:
            total_count = await Trip.find(base_query).count()
            filtered_count = total_count
        else:
            extra_filters = {k: v for k, v in query.items() if k not in base_query}
            facet_result = await aggregate_to_list(
                Trip,
                [
                    {"$match": base_query},
                    {
                        "$facet": {
                            "total": [{"$count": "n"}],
                            "filtered": [
                                {"$match": extra_filters},
                                {"$count": "n"},
                            ],
                        }
                    },
                ],
                length=1,
            )
            row = facet_result[0] if facet_result else {}
            total_count = (
                row.get("total", [{}])[0].get("n", 0) if row.get("total") else 0
            )
            filtered_count = (
                row.get("filtered", [{}])[0].get("n", 0) if row.get("filtered") else 0
            )

        active_filtered_query = {
            "$and": [query, {"inactive": {"$ne": True}}],
        }
        summary_results = await aggregate_to_list(
            Trip,
            [
                {"$match": active_filtered_query},
                build_trip_duration_fields_stage(include_day_key=False),
                {
                    "$addFields": {
                        "routeStart": {
                            "$ifNull": [
                                "$startLocation.formatted_address",
                                "$startLocation",
                            ]
                        },
                        "routeEnd": {
                            "$ifNull": [
                                "$destination.formatted_address",
                                "$destination",
                            ]
                        },
                    }
                },
                {
                    "$addFields": {
                        "validDistance": {
                            "$cond": [
                                {"$gte": ["$distance", 0]},
                                "$distance",
                                None,
                            ]
                        },
                        "validFuel": {
                            "$cond": [
                                {"$gte": ["$fuelConsumed", 0]},
                                "$fuelConsumed",
                                None,
                            ]
                        },
                    }
                },
                {
                    "$facet": {
                        "summary": [
                            {
                                "$group": {
                                    "_id": None,
                                    "totalTrips": {"$sum": 1},
                                    "totalDistance": {
                                        "$sum": {"$ifNull": ["$validDistance", 0.0]}
                                    },
                                    "distanceTripCount": {
                                        "$sum": {
                                            "$cond": [
                                                {"$ne": ["$validDistance", None]},
                                                1,
                                                0,
                                            ]
                                        }
                                    },
                                    "totalDurationSeconds": {
                                        "$sum": {"$ifNull": ["$duration_seconds", 0.0]}
                                    },
                                    "durationTripCount": {
                                        "$sum": {
                                            "$cond": [
                                                {"$ne": ["$duration_seconds", None]},
                                                1,
                                                0,
                                            ]
                                        }
                                    },
                                    "totalFuel": {
                                        "$sum": {"$ifNull": ["$validFuel", 0.0]}
                                    },
                                    "fuelTripCount": {
                                        "$sum": {
                                            "$cond": [
                                                {"$ne": ["$validFuel", None]},
                                                1,
                                                0,
                                            ]
                                        }
                                    },
                                    "longestDistance": {"$max": "$validDistance"},
                                }
                            }
                        ],
                        "frequentRoutes": [
                            {
                                "$group": {
                                    "_id": {
                                        "start": "$routeStart",
                                        "end": "$routeEnd",
                                    },
                                    "count": {"$sum": 1},
                                }
                            },
                            {"$match": {"count": {"$gt": 3}}},
                        ],
                    }
                },
            ],
            length=1,
        )
        summary_result = summary_results[0] if summary_results else {}
        summary_rows = summary_result.get("summary") or []
        summary_row = summary_rows[0] if summary_rows else {}
        frequent_route_keys = {
            (start_label, end_label)
            for route in summary_result.get("frequentRoutes") or []
            if isinstance(route, dict)
            for route_id in [route.get("_id")]
            if isinstance(route_id, dict)
            for start_label, end_label in [
                (
                    _location_label(route_id.get("start")),
                    _location_label(route_id.get("end")),
                )
            ]
            if start_label is not None and end_label is not None
        }
        total_trips = int(summary_row.get("totalTrips") or 0)
        distance_trip_count = int(summary_row.get("distanceTripCount") or 0)
        duration_trip_count = int(summary_row.get("durationTripCount") or 0)
        fuel_trip_count = int(summary_row.get("fuelTripCount") or 0)
        filtered_summary = {
            "totalTrips": total_trips,
            "totalDistance": (
                float(summary_row.get("totalDistance") or 0.0)
                if distance_trip_count == total_trips
                else None
            ),
            "distanceTripCount": distance_trip_count,
            "totalDurationSeconds": (
                float(summary_row.get("totalDurationSeconds") or 0.0)
                if duration_trip_count == total_trips
                else None
            ),
            "durationTripCount": duration_trip_count,
            "totalFuel": (
                float(summary_row.get("totalFuel") or 0.0)
                if fuel_trip_count == total_trips
                else None
            ),
            "fuelTripCount": fuel_trip_count,
            "longestDistance": (
                float(summary_row["longestDistance"])
                if summary_row.get("longestDistance") is not None
                else None
            ),
        }

        sort_column = None
        sort_direction = -1
        if isinstance(order, list) and order and isinstance(columns, list):
            first_order = order[0] if isinstance(order[0], dict) else {}
            column_index = first_order.get("column")
            column_dir = first_order.get("dir", "asc")
            if (
                column_index is not None
                and isinstance(column_index, int)
                and 0 <= column_index < len(columns)
                and isinstance(columns[column_index], dict)
            ):
                sort_column = columns[column_index].get("data")
                sort_direction = -1 if column_dir == "desc" else 1

        if not sort_column:
            sort_column = "startTime"
            sort_direction = -1

        sortable_columns = {
            "transactionId",
            "imei",
            "vin",
            "startTime",
            "endTime",
            "duration",
            "distance",
            "startLocation",
            "destination",
            "maxSpeed",
            "avgSpeed",
            "totalIdleDuration",
            "fuelConsumed",
            "estimated_cost",
            "startOdometer",
            "endOdometer",
            "vehicleLabel",
            "status",
            "source",
            "inactive",
            "matchStatus",
            "pointsRecorded",
            "startTimeZone",
            "endTimeZone",
        }
        if sort_column not in sortable_columns:
            sort_column = "startTime"
            sort_direction = -1

        # Determine if we need to use aggregation for sorting
        use_aggregation = False
        pipeline = [{"$match": query}]

        if sort_column == "estimated_cost":
            use_aggregation = True
            pipeline.extend(
                [
                    {
                        "$lookup": {
                            "from": "gas_fillups",
                            "let": {
                                "tripImei": "$imei",
                                "tripRefTime": {
                                    "$ifNull": ["$endTime", "$startTime"]
                                },
                            },
                            "pipeline": [
                                {
                                    "$match": {
                                        "$expr": {
                                            "$and": [
                                                {"$ne": ["$imei", None]},
                                                {"$ne": ["$imei", ""]},
                                                {"$ne": ["$$tripImei", None]},
                                                {"$ne": ["$$tripImei", ""]},
                                                {"$eq": ["$imei", "$$tripImei"]},
                                                {"$ne": ["$$tripRefTime", None]},
                                                {
                                                    "$lte": [
                                                        "$fillup_time",
                                                        "$$tripRefTime",
                                                    ]
                                                },
                                            ]
                                        }
                                    }
                                },
                                {
                                    "$addFields": {
                                        "costGallons": {
                                            "$convert": {
                                                "input": "$gallons",
                                                "to": "double",
                                                "onError": None,
                                                "onNull": None,
                                            }
                                        },
                                        "costTotal": {
                                            "$convert": {
                                                "input": "$total_cost",
                                                "to": "double",
                                                "onError": None,
                                                "onNull": None,
                                            }
                                        },
                                        "costPrice": {
                                            "$convert": {
                                                "input": "$price_per_gallon",
                                                "to": "double",
                                                "onError": None,
                                                "onNull": None,
                                            }
                                        },
                                    }
                                },
                                {
                                    "$addFields": {
                                        "effectivePrice": {
                                            "$cond": [
                                                {
                                                    "$and": [
                                                        {"$gt": ["$costGallons", 0]},
                                                        {"$ne": ["$costTotal", None]},
                                                    ]
                                                },
                                                {
                                                    "$divide": [
                                                        "$costTotal",
                                                        "$costGallons",
                                                    ]
                                                },
                                                "$costPrice",
                                            ]
                                        }
                                    }
                                },
                                {"$match": {"effectivePrice": {"$gt": 0}}},
                                {"$sort": {"fillup_time": -1}},
                                {"$limit": 1},
                                {"$project": {"_id": 0, "effectivePrice": 1}},
                            ],
                            "as": "costFillup",
                        }
                    },
                    {
                        "$addFields": {
                            "costFuel": {
                                "$convert": {
                                    "input": "$fuelConsumed",
                                    "to": "double",
                                    "onError": None,
                                    "onNull": None,
                                }
                            },
                            "costPrice": {
                                "$arrayElemAt": [
                                    "$costFillup.effectivePrice",
                                    0,
                                ]
                            },
                        }
                    },
                    {
                        "$addFields": {
                            "estimatedCostSort": {
                                "$cond": [
                                    {
                                        "$and": [
                                            {"$ne": ["$costFuel", None]},
                                            {"$gt": ["$costPrice", 0]},
                                        ]
                                    },
                                    {"$multiply": ["$costFuel", "$costPrice"]},
                                    None,
                                ]
                            },
                        }
                    },
                    {
                        "$addFields": {
                            "estimatedCostMissing": {
                                "$cond": [
                                    {"$eq": ["$estimatedCostSort", None]},
                                    1,
                                    0,
                                ]
                            }
                        }
                    },
                    {
                        "$sort": {
                            "estimatedCostMissing": 1,
                            "estimatedCostSort": sort_direction,
                            "startTime": -1,
                        }
                    },
                ]
            )

        elif sort_column == "vehicleLabel":
            use_aggregation = True
            # Join with vehicles to get the label
            pipeline.extend(
                [
                    {
                        "$lookup": {
                            "from": "vehicles",
                            "localField": "vin",
                            "foreignField": "vin",
                            "as": "vehicle_docs",
                        },
                    },
                    {
                        "$addFields": {
                            "vehicle_doc": {"$arrayElemAt": ["$vehicle_docs", 0]},
                        },
                    },
                    {
                        "$addFields": {
                            "vehicleLabelSort": {
                                "$cond": {
                                    "if": {
                                        "$ifNull": ["$vehicle_doc.custom_name", False],
                                    },
                                    "then": "$vehicle_doc.custom_name",
                                    "else": {
                                        "$cond": {
                                            "if": {
                                                "$or": [
                                                    {
                                                        "$ifNull": [
                                                            "$vehicle_doc.make",
                                                            False,
                                                        ],
                                                    },
                                                    {
                                                        "$ifNull": [
                                                            "$vehicle_doc.model",
                                                            False,
                                                        ],
                                                    },
                                                ],
                                            },
                                            "then": {
                                                "$concat": [
                                                    {
                                                        "$ifNull": [
                                                            {
                                                                "$toString": "$vehicle_doc.year",
                                                            },
                                                            "",
                                                        ],
                                                    },
                                                    " ",
                                                    {
                                                        "$ifNull": [
                                                            "$vehicle_doc.make",
                                                            "",
                                                        ],
                                                    },
                                                    " ",
                                                    {
                                                        "$ifNull": [
                                                            "$vehicle_doc.model",
                                                            "",
                                                        ],
                                                    },
                                                ],
                                            },
                                            "else": {
                                                "$ifNull": [
                                                    "$vehicle_doc.vin",
                                                    "$imei",
                                                ],
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    },
                    {"$sort": {"vehicleLabelSort": sort_direction, "startTime": -1}},
                ],
            )

        elif sort_column == "duration":
            use_aggregation = True
            pipeline.extend(
                [
                    build_trip_duration_fields_stage(include_day_key=False),
                    {"$sort": {"duration_seconds": sort_direction, "startTime": -1}},
                ],
            )

        elif sort_column in [
            "distance",
            "maxSpeed",
            "avgSpeed",
            "totalIdleDuration",
            "fuelConsumed",
            "startOdometer",
            "endOdometer",
        ]:
            use_aggregation = True
            pipeline.extend(
                [
                    build_numeric_sort_field_stage(sort_column),
                    {"$sort": {"sortVal": sort_direction, "startTime": -1}},
                ],
            )

        elif sort_column in {"startLocation", "destination"}:
            use_aggregation = True
            pipeline.extend(
                [
                    {
                        "$addFields": {
                            "locationSort": {
                                "$toLower": {
                                    "$cond": [
                                        {
                                            "$eq": [
                                                {"$type": f"${sort_column}"},
                                                "object",
                                            ],
                                        },
                                        {
                                            "$ifNull": [
                                                f"${sort_column}.formatted_address",
                                                "",
                                            ],
                                        },
                                        {"$ifNull": [f"${sort_column}", ""]},
                                    ],
                                },
                            },
                        },
                    },
                    {"$sort": {"locationSort": sort_direction, "startTime": -1}},
                ],
            )

        if use_aggregation:
            pipeline.extend(
                [
                    {"$skip": start},
                    {"$limit": length},
                ],
            )
            trips_list = await aggregate_to_list(Trip, pipeline)
        else:
            # Use Beanie query builder for standard sorts
            trips_query = Trip.find(query)
            if sort_column == "vehicleLabel":
                # Keep this branch deterministic when aggregation is skipped.
                sort_column = "imei"

            if sort_direction == -1:
                trips_query = trips_query.sort(f"-{sort_column}")
            else:
                trips_query = trips_query.sort(sort_column)
            trips_list = await trips_query.skip(start).limit(length).to_list()

        formatted_data = []
        for trip in trips_list:
            # Handle both Beanie models and aggregation dicts
            trip_dict = trip.model_dump() if isinstance(trip, Trip) else trip
            normalized_trip = TripSerializer.to_dict(trip_dict)

            imei = trip_dict.get("imei", "")
            start_location = trip_dict.get("startLocation", "Unknown")
            if isinstance(start_location, dict):
                start_location = start_location.get("formatted_address", "Unknown")

            destination = trip_dict.get("destination", "Unknown")
            if isinstance(destination, dict):
                destination = destination.get("formatted_address", "Unknown")

            total_idle_duration = trip_dict.get("totalIdleDuration", 0)
            start_tz = normalized_trip.get("startTimeZone")
            end_tz = normalized_trip.get("endTimeZone")

            formatted_trip = {
                "transactionId": trip_dict.get("transactionId", ""),
                "imei": imei,
                "vin": trip_dict.get("vin"),
                "source": normalized_trip.get("source"),
                "status": normalized_trip.get("status"),
                "startTime": normalized_trip.get("startTime"),
                "endTime": normalized_trip.get("endTime"),
                "startTimeZone": start_tz,
                "endTimeZone": end_tz,
                "duration": normalized_trip.get("duration"),
                "distance": normalized_trip.get("distance"),
                "startLocation": start_location,
                "destination": destination,
                "maxSpeed": normalized_trip.get("maxSpeed"),
                "avgSpeed": normalized_trip.get("avgSpeed"),
                "totalIdleDuration": total_idle_duration,
                "fuelConsumed": normalized_trip.get("fuelConsumed"),
                "estimated_cost": TripCostService.calculate_trip_cost(
                    trip_dict,
                    price_map,
                ),
                "hardBrakingCounts": normalized_trip.get("hardBrakingCounts"),
                "hardAccelerationCounts": normalized_trip.get("hardAccelerationCounts"),
                "startOdometer": normalized_trip.get("startOdometer"),
                "endOdometer": normalized_trip.get("endOdometer"),
                "matchStatus": normalized_trip.get("matchStatus"),
                "matched_at": normalized_trip.get("matched_at"),
                "pointsRecorded": normalized_trip.get("pointsRecorded")
                or count_line_points(extract_trip_preview_geometry(trip_dict)),
                "previewPath": build_trip_preview_path(trip_dict),
                "inactive": bool(trip_dict.get("inactive")),
                "inactiveAt": normalized_trip.get("inactiveAt"),
                "inactiveReason": normalized_trip.get("inactiveReason"),
            }
            distance = normalized_trip.get("distance")
            formatted_trip["isLongest"] = bool(
                not formatted_trip["inactive"]
                and isinstance(distance, int | float)
                and distance > 10
                and filtered_summary["longestDistance"] is not None
                and distance == filtered_summary["longestDistance"]
            )
            route_key = (
                _location_label(start_location),
                _location_label(destination),
            )
            formatted_trip["isFrequentRoute"] = bool(
                not formatted_trip["inactive"]
                and route_key[0] is not None
                and route_key[1] is not None
                and route_key in frequent_route_keys
            )
            formatted_data.append(formatted_trip)

        # Enrich with vehicle metadata if available
        vins: set[str] = set()
        imeis: set[str] = set()
        for trip in formatted_data:
            vin = _normalize_identifier(trip.get("vin"))
            imei = _normalize_identifier(trip.get("imei"))
            if vin:
                vins.add(vin)
            if imei:
                imeis.add(imei)

        vehicle_by_vin: dict[str, dict[str, Any]] = {}
        vehicle_by_imei: dict[str, dict[str, Any]] = {}

        if vins:
            vehicles_vin = await Vehicle.find(In(Vehicle.vin, list(vins))).to_list()
            for vehicle in vehicles_vin:
                vehicle_doc = vehicle.model_dump()
                vin = _normalize_identifier(vehicle_doc.get("vin"))
                if vin:
                    vehicle_by_vin[vin] = vehicle_doc

        if imeis:
            vehicles_imei = await Vehicle.find(
                In(Vehicle.imei, list(imeis)),
            ).to_list()
            for vehicle in vehicles_imei:
                vehicle_doc = vehicle.model_dump()
                imei = _normalize_identifier(vehicle_doc.get("imei"))
                if not imei:
                    continue
                current = vehicle_by_imei.get(imei)
                if current is None or _is_preferred_vehicle_candidate(
                    vehicle_doc,
                    current,
                ):
                    vehicle_by_imei[imei] = vehicle_doc

        for trip in formatted_data:
            vin = _normalize_identifier(trip.get("vin"))
            imei = _normalize_identifier(trip.get("imei"))

            vehicle = _select_vehicle_for_trip(
                vin=vin,
                imei=imei,
                vehicle_by_vin=vehicle_by_vin,
                vehicle_by_imei=vehicle_by_imei,
            )

            trip_vin = vin or _normalize_identifier((vehicle or {}).get("vin"))
            custom_name = vehicle.get("custom_name") if vehicle else None
            make = (vehicle or {}).get("make")
            model = (vehicle or {}).get("model")
            year = (vehicle or {}).get("year")

            if custom_name:
                vehicle_label = custom_name
            elif make or model or year:
                vehicle_label = " ".join(
                    str(part) for part in [year, make, model] if part
                ).strip()
            elif trip_vin:
                vehicle_label = f"VIN {trip_vin}"
            elif imei:
                vehicle_label = f"IMEI {imei}"
            else:
                vehicle_label = "Unknown vehicle"

            trip["vehicleLabel"] = vehicle_label
            trip["vin"] = trip_vin

        return {
            "draw": draw,
            "recordsTotal": total_count,
            "recordsFiltered": filtered_count,
            "filteredSummary": filtered_summary,
            "data": formatted_data,
        }

    @staticmethod
    async def get_invalid_trips():
        """
        Get all invalid trips for review.

        Returns:
            dict with status, trips list, and count
        """
        # Use Beanie projection
        trips = (
            await Trip.find(
                enforce_bouncie_source({"invalid": True}),
                projection_model=None,  # Use dict projection
            )
            .sort(-Trip.validated_at)
            .limit(1000)
            .to_list()
        )

        # Convert Beanie models to dicts for response
        trips_data = []
        for trip in trips:
            if isinstance(trip, Trip):
                trip_id = str(trip.id)
                data = trip.model_dump()
            else:
                trip_id = str(trip.get("_id"))
                data = trip

            trip_dict = {
                "id": trip_id,
                "transaction_id": data.get("transactionId"),
                "start_time": data.get("startTime"),
                "end_time": data.get("endTime"),
                "distance": data.get("distance"),
                "invalidation_reason": data.get("validation_message"),
                "source": data.get("source"),
                "validated_at": data.get("validated_at"),
            }
            trips_data.append(trip_dict)

        return {
            "status": "success",
            "trips": trips_data,
            "count": len(trips_data),
        }
