from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from analytics.services.dashboard_service import DashboardService
from db.aggregation_utils import build_mongo_tz_valid_expr


@pytest.mark.asyncio
async def test_get_driving_insights_uses_one_population(monkeypatch):
    aggregate = AsyncMock(
        return_value=[
            {
                "totals": [{"total_trips": 4, "distances": [10, 4, None, 0]}],
                "destinations": [
                    {
                        "_id": "Office",
                        "visits": 2,
                        "visit_days": 1,
                        "distance": 4,
                        "distance_count": 2,
                        "total_duration": 120,
                        "isCustomPlace": True,
                    },
                    {
                        "_id": "123 Main St",
                        "visits": 1,
                        "visit_days": 1,
                        "distance": 10,
                        "distance_count": 1,
                        "total_duration": 20,
                    },
                ],
                "starts": [
                    {
                        "_id": {"date": "2026-09-07", "dayOfWeek": 2, "hour": 8},
                        "tripCount": 2,
                        "totalDistance": 4,
                        "distanceCount": 1,
                        "duration": 120,
                    },
                    {
                        "_id": {"date": "2026-09-07", "dayOfWeek": 2, "hour": 9},
                        "tripCount": 2,
                        "totalDistance": 10,
                        "distanceCount": 2,
                        "duration": 20,
                    },
                ],
            }
        ]
    )
    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list", aggregate
    )
    result = await DashboardService.get_driving_insights(
        {}, include_movement=False, include_patterns=True
    )
    aggregate.assert_awaited_once()
    assert result["most_visited"]["location"] == "Office"
    assert result["most_visited"]["count"] == 2
    assert result["most_visited"]["isCustomPlace"] is True
    assert result["median_distance"] == 4
    assert result["distance_count"] == 3
    assert "distances" not in result
    assert result["patterns"]["daily_distances"] == [
        {"date": "2026-09-07", "distance": 14, "count": 4, "distance_count": 3}
    ]
    assert result["records"]["max_day_duration"]["duration_seconds"] == 140


@pytest.mark.asyncio
async def test_get_driving_insights_movement_default_includes_metric_basis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_aggregate_to_list = AsyncMock(
        return_value=[{"totals": [{"total_trips": 2, "total_distance": 24.5}]}]
    )

    async def failing_mobility(_query):
        msg = "mobility failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list",
        fake_aggregate_to_list,
    )
    monkeypatch.setattr(
        "analytics.services.dashboard_service.MobilityInsightsService.get_mobility_insights",
        failing_mobility,
    )

    result = await DashboardService.get_driving_insights({})

    movement = result["movement"]
    assert movement["trip_count"] == 0
    assert movement["profiled_trip_count"] == 0
    assert movement["analyzed_trip_count"] == 0
    assert movement["analysis_scope"]["geometry_source"] == "matchedGps"
    assert movement["metric_basis"]["top_streets_primary"] == "distinct_trips"
    assert movement["metric_basis"]["top_segments_primary"] == "distinct_trips"
    assert movement["metric_basis"]["map_cells_intensity"] == "distinct_trips"
    assert movement["validation"]["errors"] == []


@pytest.mark.asyncio
async def test_get_driving_insights_pairs_fuel_and_distance_for_mpg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipelines: list[list[dict]] = []

    async def fake_aggregate_to_list(_model, pipeline, **_kwargs):
        pipelines.append(pipeline)
        return []

    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list",
        fake_aggregate_to_list,
    )

    await DashboardService.get_driving_insights({}, include_movement=False)

    group = pipelines[0][2]["$facet"]["totals"][0]["$group"]
    fuel_condition = group["fuel_consumed_for_mpg"]["$sum"]["$cond"][0]
    distance_condition = group["fuel_distance"]["$sum"]["$cond"][0]
    assert fuel_condition == distance_condition
    assert group["fuel_consumed_for_mpg"]["$sum"]["$cond"][1] == "$fuel"
    assert group["fuel_distance"]["$sum"]["$cond"][1] == "$distance"


@pytest.mark.asyncio
async def test_get_metrics_returns_aggregated_trip_totals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_aggregate_to_list(*_args, **_kwargs):
        return [
            {
                "total_trips": 2,
                "total_distance": 30.0,
                "avg_distance": 15.0,
                "max_speed": 70.0,
                "avg_speed": 30.0,
                "total_duration_seconds": 3600.0,
                "start_hours_local": [10, 12],
            },
        ]

    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list",
        fake_aggregate_to_list,
    )

    result = await DashboardService.get_metrics({})

    assert result["total_trips"] == 2
    assert result["total_distance"] == "30.0"
    assert result["avg_distance"] == "15.0"
    assert result["avg_start_time"] == "11:00 AM"
    assert result["total_driving_time"] == "1:00"
    assert result["avg_speed"] == "30.0"
    assert result["max_speed"] == "70.0"


@pytest.mark.asyncio
async def test_get_metrics_preserves_minutes_and_wraps_midnight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_pipeline = None

    async def fake_aggregate_to_list(_model, pipeline, **_kwargs):
        nonlocal captured_pipeline
        captured_pipeline = pipeline
        return [
            {
                "total_trips": 2,
                "total_distance": 110.0,
                "avg_distance": 55.0,
                "max_speed": 70.0,
                "avg_speed": 10.0,
                "total_duration_seconds": 3600.0,
                "start_hours_local": [23.5, 0.5],
            }
        ]

    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list",
        fake_aggregate_to_list,
    )

    result = await DashboardService.get_metrics({})

    assert result["avg_start_time"] == "12:00 AM"
    assert result["avg_speed"] == "10.0"
    assert captured_pipeline is not None
    add_fields = captured_pipeline[1]["$addFields"]
    assert "$minute" in str(add_fields["startHourLocal"])
    timezone_guard = add_fields["startHourLocal"]["$cond"]["if"]["$and"]
    assert build_mongo_tz_valid_expr("startTime") in timezone_guard
    group = captured_pipeline[2]["$group"]
    assert "paired_distance" in group
    assert "paired_duration_seconds" in group


@pytest.mark.asyncio
async def test_get_metrics_reports_undefined_opposite_start_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_aggregate_to_list(*_args, **_kwargs):
        return [{"total_trips": 2, "start_hours_local": [0.0, 12.0]}]

    monkeypatch.setattr(
        "analytics.services.dashboard_service.aggregate_to_list",
        fake_aggregate_to_list,
    )

    result = await DashboardService.get_metrics({})

    assert result["avg_start_time"] == "--:--"
