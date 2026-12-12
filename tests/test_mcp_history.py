"""Synthetic regression checks for Every Street historical analysis."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pydantic import ValidationError
from shapely.geometry import LineString, box, mapping

from core.bouncie_normalization import normalize_rest_trip_payload
from core.http.valhalla import ValhallaClient
from every_street_mcp.analysis import Query, execute
from every_street_mcp.coverage import replay, road_streaks
from every_street_mcp.missions import score_route, waypoints
from every_street_mcp.quality import task_status
from every_street_mcp.regions import boundary_page, clip_trip
from every_street_mcp.stops import pair_stops, stop_summary
from every_street_mcp.trip_data import trip_details, trip_summary
from every_street_mcp.vehicles import calibrations, crossing, estimate, readings
from every_street_mcp.windows import bounds, date_query, zone
from geo_coverage.services.geo_coverage_service import miles_inside
from tasks.registry import is_manual_only
from trips.services.bouncie_ingest_runtime import dedupe_trips_by_transaction_id

DENVER = zone("America/Denver")
NOW = datetime(2026, 1, 2, 6, 30, tzinfo=UTC)


def test_calendar_bounds_dst_inclusive_dates_and_offset_instants():
    low, high = bounds("2026-03-08", "2026-03-08")
    assert high - low == timedelta(hours=23)
    low, high = bounds("2026-11-01", "2026-11-01")
    assert high - low == timedelta(hours=25)
    query, low, high = date_query("last_30_days", "2026-01-01", "2026-01-01")
    assert low.hour == high.hour == 7
    assert low < NOW < high
    assert query["startTime"] == {"$gte": low, "$lt": high}
    assert bounds(None, "2026-01-01T23:30:00-07:00")[1] == NOW
    with pytest.raises(ValueError):
        bounds("2026-03-08T02:30:00", None)
    with pytest.raises(ValueError):
        bounds(None, None, "not/a/zone")
    with pytest.raises(ValueError):
        bounds("2026-02-01", "2026-01-01")


def test_only_measured_samples_survive_rest_normalization_and_retry():
    raw = {
        "transactionId": "t",
        "gps": {"type": "LineString", "coordinates": [[1, 2], [3, 4]]},
    }
    assert "coordinates" not in normalize_rest_trip_payload(raw)
    richer = normalize_rest_trip_payload(
        {
            **raw,
            "tripData": [
                {
                    "gps": {"lat": 2, "lon": 1, "heading": 0},
                    "timestamp": NOW,
                    "speed": 0,
                },
                {"gps": {"lat": 4, "lon": 3}, "speed": 50},
            ],
        }
    )
    extra = normalize_rest_trip_payload(
        {
            **raw,
            "coordinates": [
                {"lat": 2, "lon": 1, "timestamp": NOW.isoformat(), "elevation": 1234},
            ],
        }
    )
    (row,) = dedupe_trips_by_transaction_id([richer, extra])
    data = trip_details({"_id": "id", **row}, "samples", 0, 50)
    assert data["point_counts"]["samples"] == 1
    sample = data["track"]["samples"][0]
    assert sample["speed_mph"] == sample["heading_degrees"] == 0
    assert sample["elevation"] == 1234
    assert sample["timestamp"] == "2026-01-02T06:30:00Z"
    assert data["point_counts"]["raw"] == 2


def test_endpoint_labels_resolve_saved_place_then_geocoded_name_or_address():
    row = {
        "_id": "id",
        "imei": "secret",
        "destinationPlaceId": "abc",
        "destination": {"name": "Work", "formatted_address": "123 St"},
        "startLocation": "Home",
        "vin": "private",
    }
    assert trip_summary(row, {"abc": "Office"})["destination_name"] == "Office"
    assert trip_summary(row)["destination_name"] == "Work"
    del row["destination"]["name"]
    public = trip_summary(row)
    assert public["destination_name"] == "123 St"
    assert public["origin_name"] == "Home"
    assert "secret" not in str(public)
    assert "private" not in str(public)


def test_replay_partial_credit_manual_gains_and_local_day():
    low, high = bounds("2026-01-01", "2026-01-01")
    entries = [
        {
            "occurred_at": dt.isoformat(),
            "new_segment_ids": ids,
            "resulting_miles": total,
            "source": source,
        }
        for dt, ids, total, source in [
            (low - timedelta(seconds=1), ["a"], 0.1, "trip"),
            (low, ["a", "b"], 0.4, "manual"),
            (NOW, ["b", "c"], 0.9, "trip"),
            (high, ["c"], 1, "trip"),
        ]
    ]
    before, after, rows = replay(
        entries, {"a": "First", "b": "Second", "c": "Third"}, low, high, DENVER
    )
    assert (before, after) == (0.1, 0.9)
    assert rows[0]["first_time_streets"] == ["Second"]
    assert rows[0]["source"] == "manual"
    assert rows[1]["street_names"] == ["Second", "Third"]
    assert rows[1]["first_time_streets"] == ["Third"]
    assert rows[1]["date"] == "2026-01-01"
    assert replay(entries, {}, high + timedelta(days=1), None, DENVER) == (1, 1, [])


def test_streaks_reset_across_segments_of_same_named_street():
    events = [
        {
            "trip_id": str(i),
            "occurred_at": (NOW + timedelta(hours=i)).isoformat(),
            "segment_ids": ids,
        }
        for i, ids in enumerate([["a", "b"], ["c"], ["b"], ["d"]])
    ]
    streaks = road_streaks(events, {"a": "Oak", "b": "OAK", "c": "Ash", "d": "Maple"})
    assert [r["trip_count"] for r in streaks] == [1, 2, 2, 3]
    assert streaks[-1]["elapsed_hours"] == 2


def test_same_vehicle_only_overnight_and_departure_after_window():
    def trip(key, hour, vehicle, origin, dest):
        return {
            "_start": NOW + timedelta(hours=hour),
            "_end": NOW + timedelta(hours=hour, minutes=5),
            "_origin": origin,
            "_destination": dest,
            "_vehicle": vehicle,
            "id": key,
            "vehicle_id": vehicle,
            "destination_name": "Address",
        }

    trips = [
        trip("a", 0, "one", [0, 0], [1, 2]),
        trip("b", 0, "two", [1, 2], [1, 2]),
        trip("c", 2, "one", [1.00001, 2], [3, 4]),
        trip("d", 3, "one", [4, 5], [3, 4]),
    ]
    rows = pair_stops(trips, [], DENVER, 100, *bounds("2026-01-01", "2026-01-01"))
    assert len(rows) == 2
    assert rows[0]["departure_trip_id"] == "c"
    assert rows[0]["overnight"]
    assert rows[0]["parked_minutes"] == 115
    assert rows[1]["parked_minutes"] is None
    assert rows[1]["site_id"] == rows[0]["site_id"]
    assert stop_summary(rows)["distinct_arrival_days"] == 1
    assert stop_summary(rows)["paired_visits"] == 1
    places = [{"_id": "id", "name": "Job", "geometry": mapping(box(0, 1, 2, 3))}]
    all_rows = pair_stops(trips, places, DENVER, 100)
    assert all_rows[0]["place_name"] == "Job"
    assert all_rows[0]["match"] == "saved_place"
    assert all_rows[2]["match"] == "location_gap"


def test_read_only_query_group_sort_filter_and_pagination():
    rows = [
        {"route.name": r, "date": d, "miles": m}
        for r, d, m in [
            ("West", "A", 3),
            ("East", "A", 8),
            ("West", "A", 1),
            ("East", "B", 4),
            ("East", "C", None),
        ]
    ]
    plan = Query.model_validate(
        {
            "filters": [{"field": "miles", "op": "gte", "value": 1}],
            "any_of": [{"field": "route.name", "op": "contains", "value": "e"}],
            "group_by": ["route.name"],
            "metrics": [
                {"op": "count_distinct", "field": "date", "alias": "days"},
                {"op": "sum", "field": "miles", "alias": "distance"},
                {"op": "median", "field": "miles", "alias": "mid"},
            ],
            "sort": [{"field": "distance", "descending": True}],
            "having": [{"field": "days", "op": "gt", "value": 0}],
        }
    )
    a = execute(rows, plan, 0, 1)
    assert a["rows"] == [{"route.name": "East", "days": 2, "distance": 12, "mid": 6}]
    assert a["total"] == 2
    assert a["matched_rows"] == 4
    assert a["next_offset"] == 1
    assert execute(rows, plan, 1, 1)["rows"][0]["days"] == 1
    assert execute(rows, Query(metrics=[{"op": "count", "alias": "n"}]), 0, 1)[
        "rows"
    ] == [{"n": 5}]
    with pytest.raises(ValidationError):
        Query.model_validate({"pipeline": [{"$out": "private"}]})
    with pytest.raises(ValidationError):
        Query.model_validate(
            {"filters": [{"field": "date", "op": "eq", "value": {"$gt": 0}}]}
        )
    with pytest.raises(ValueError, match="Unknown"):
        execute(rows, Query(select=["imei"]), 0, 5)


def test_odometer_offsets_exclude_estimated_and_distant_fills_and_find_crossing():
    points = readings(
        [
            {
                "_id": "trip",
                "startTime": NOW,
                "endTime": NOW + timedelta(hours=1),
                "startOdometer": 1000,
                "endOdometer": 1100,
            }
        ]
    )

    def fill(minutes, odometer, estimated=False):
        return {
            "id": "fill",
            "fillup_time": (NOW + timedelta(minutes=minutes)).isoformat(),
            "odometer_miles": odometer,
            "odometer_source": "manual",
            "odometer_is_estimated": estimated,
        }

    anchors = calibrations(
        points, [fill(0, 900), fill(30, 951, True), fill(60, 998), fill(300, 2000)]
    )
    assert len(anchors) == 2
    assert (
        estimate(points, anchors, NOW + timedelta(minutes=30))["estimated_miles"] == 949
    )
    assert estimate(points, [], NOW)["estimated_miles"] is None
    assert (
        crossing(points, anchors, 949)["estimated_at"]
        == (NOW + timedelta(minutes=30)).isoformat()
    )
    assert crossing(points, anchors, 1200)["status"] == "not_observed"
    assert points[-1][1] == 1100


def test_multi_leg_routing_counts_backtracking_and_only_uncovered_intervals():
    route = ValhallaClient._normalize_route_response(
        {
            "trip": {
                "legs": [
                    {
                        "summary": {"length": 1, "time": 120},
                        "shape": {"coordinates": [[0, 0], [1, 0]]},
                    },
                    {
                        "summary": {"length": 1, "time": 120},
                        "shape": {"coordinates": [[1, 0], [0, 0]]},
                    },
                ]
            }
        }
    )
    assert route["geometry"]["coordinates"] == [[0, 0], [1, 0], [0, 0]]
    assert route["distance_meters"] == 2000
    assert route["duration_seconds"] == 240
    index = SimpleNamespace(
        find_coverage_intervals=lambda line: {"a": {"intervals": [[0, 1]]}},
        segments=[SimpleNamespace(segment_id="a")],
        segment_geoms_meters=[LineString([[0, 0], [1, 0]])],
        to_meters=lambda x, y: (x, y),
        to_wgs84=lambda x, y: (x, y),
    )
    inventory = {
        "a": {"intervals": [[0, 0.5]], "length_miles": 0.6, "street_name": "Oak"}
    }
    score = score_route(route, index, inventory, 10)
    assert score["new_miles"] == pytest.approx(0.3)
    assert score["repeated_miles"] + score[
        "outside_or_unmatched_miles"
    ] == pytest.approx(2000 / 1609.344 - 0.3)
    assert score["estimated_duration_minutes"] > 4
    assert waypoints(index, inventory, [0, 0], [0, 0], None) == [
        [[0, 0], [0.75, 0], [0, 0]]
    ]


def test_region_clipping_preserves_retraced_distance_and_boundary_pages():
    geom = box(-1, -1, 1, 1)
    once = miles_inside(LineString([[-2, 0], [0, 0]]), geom)
    track = LineString([[-2, 0], [0, 0], [-2, 0]])
    assert miles_inside(track, geom) == pytest.approx(2 * once)
    trip = clip_trip(
        {
            "_id": "a",
            "startTime": NOW,
            "geometry": {
                "type": "LineString",
                "coordinates": [[-2, 0], [0, 0], [-2, 0]],
            },
        },
        geom,
    )
    assert not trip["stopped"]
    assert trip["miles"] == pytest.approx(2 * once)
    assert boundary_page(mapping(geom), 1, 2)["next_offset"] == 3


@pytest.mark.asyncio
async def test_recurring_routes_scheduled_after_changes(monkeypatch):
    from tasks import recurring_routes as task

    assert not is_manual_only("build_recurring_routes")
    history = SimpleNamespace(find_one=AsyncMock(return_value={"start_time": NOW}))
    trips = SimpleNamespace(find_one=AsyncMock(return_value=None))
    monkeypatch.setattr(task.TaskHistory, "get_pymongo_collection", lambda: history)
    monkeypatch.setattr(task.Trip, "get_pymongo_collection", lambda: trips)

    async def record(ctx, name, callback):
        return await callback()

    monkeypatch.setattr(task, "run_task_with_history", record)
    builder = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(task, "build_recurring_routes", builder)
    assert (await task.refresh_recurring_routes({}))["status"] == "unchanged"
    builder.assert_not_awaited()
    trips.find_one.return_value = {"_id": PydanticObjectId()}
    assert (await task.refresh_recurring_routes({}))["status"] == "success"
    builder.assert_awaited_once()
    cfg = {
        "enabled": True,
        "interval_minutes": 60,
        "config": {"last_success_time": NOW},
    }
    assert (
        task_status("build_recurring_routes", cfg, False, NOW + timedelta(days=2))[
            "status"
        ]
        == "overdue"
    )
    assert task_status("build_recurring_routes", cfg, False, NOW)["status"] == "current"


def test_geographic_mileage_counts_one_visit_on_a_repeated_long_path():
    from shapely import STRtree

    from geo_coverage.services.geo_coverage_service import _record_boundary_visits

    boundary = box(-1, -1, 1, 1)
    excursions = LineString([(-2, 0), *([(0, 0), (-2, 0)] * 512)])
    metrics = {}
    visits = {}
    _record_boundary_visits(
        trip_geometry=excursions,
        boundary_tree=STRtree([boundary]),
        boundary_index_lookup={},
        boundary_shapes=[boundary],
        boundary_ids=["test"],
        visit_map=visits,
        visit_time=NOW,
        metrics=metrics,
    )
    assert metrics["test"]["tripCount"] == 1
    assert metrics["test"]["miles"] == pytest.approx(
        1024 * miles_inside(LineString([(-2, 0), (0, 0)]), boundary)
    )
