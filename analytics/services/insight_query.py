"""Shared population, measurements and labels for Insights and its trip lists."""

import sys
from typing import Any

from core.trip_source_policy import enforce_bouncie_source

SHORT_TRIP_MILES = 5


def measurement(field: str) -> dict[str, Any]:
    """Keep real zeroes distinct from missing, negative and non-finite values."""
    return {
        "$let": {
            "vars": {
                "n": {
                    "$convert": {
                        "input": f"${field}",
                        "to": "double",
                        "onError": None,
                        "onNull": None,
                    }
                }
            },
            "in": {
                "$cond": [
                    {
                        "$and": [
                            {
                                "$in": [
                                    {"$type": f"${field}"},
                                    ["string", "double", "int", "long", "decimal"],
                                ]
                            },
                            {"$gte": ["$$n", 0]},
                            {"$lte": ["$$n", sys.float_info.max]},
                        ]
                    },
                    "$$n",
                    None,
                ]
            },
        }
    }


def measured_trips(kind: str) -> dict[str, Any]:
    """Mongo filters on normalized fields, applied before sorting or paging."""
    return {
        "distance": {"numericDistance": {"$gte": 0}},
        "short": {"numericDistance": {"$gte": 0, "$lt": SHORT_TRIP_MILES}},
        "duration": {"duration_seconds": {"$gt": 0}},
        "fuel": {"fuelConsumedValue": {"$gt": 0}},
        "mpg": {"fuelConsumedValue": {"$gt": 0}, "numericDistance": {"$gte": 0}},
        "hard_braking": {"hardBrakingVal": {"$gt": 0}},
    }.get(kind, {})


def insight_query(query: dict[str, Any]) -> dict[str, Any]:
    return {
        **enforce_bouncie_source(query),
        "invalid": {"$ne": True},
        "inactive": {"$ne": True},
    }


def destination_label_expr(field: str = "destination") -> dict[str, Any]:
    """Use the same first nonempty label for grouping and exact filtering."""
    candidates = [
        f"${field}.formatted_address",
        f"${field}.formattedAddress",
        f"${field}.name",
        f"${field}.address",
        f"${field}.label",
        f"${field}",
    ]
    return {
        "$let": {
            "vars": {
                "labels": {
                    "$map": {
                        "input": candidates,
                        "as": "candidate",
                        "in": {
                            "$trim": {
                                "input": {
                                    "$convert": {
                                        "input": "$$candidate",
                                        "to": "string",
                                        "onError": "",
                                        "onNull": "",
                                    }
                                }
                            }
                        },
                    }
                }
            },
            "in": {
                "$ifNull": [
                    {
                        "$arrayElemAt": [
                            {
                                "$filter": {
                                    "input": "$$labels",
                                    "as": "label",
                                    "cond": {
                                        "$not": [
                                            {
                                                "$in": [
                                                    {"$toLower": "$$label"},
                                                    [
                                                        "",
                                                        "none",
                                                        "null",
                                                        "undefined",
                                                        "n/a",
                                                        "na",
                                                    ],
                                                ]
                                            }
                                        ]
                                    },
                                }
                            },
                            0,
                        ]
                    },
                    "",
                ]
            },
        }
    }
