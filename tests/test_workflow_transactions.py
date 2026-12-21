"""Real replica-set tests for transaction rollback and exact route identity."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from beanie import init_beanie
from fastapi import HTTPException
from pymongo import AsyncMongoClient

from db.models import (
    ALL_DOCUMENT_MODELS,
    CoverageArea,
    CoverageDriveEvent,
    CoverageState,
    GeneratedRoute,
    Job,
    Street,
    Trip,
)
from routing.route_store import (
    complete_generated_route,
    delete_generated_route,
    get_generated_route,
)
from street_coverage import trip_credit
from street_coverage.api.optimal_routes import (
    export_route_by_id,
    get_optimal_route_result,
)
from street_coverage.matching import MATCHING_VERSION

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def workflow_db():
    uri = os.environ.get("WORKFLOW_TEST_MONGO_URI")
    if not uri:
        pytest.skip("Requires an isolated replica set via WORKFLOW_TEST_MONGO_URI")
    assert "everystreet-workflow-mongo" in uri, (
        "Workflow tests must never use production Mongo"
    )
    client = AsyncMongoClient(uri, tz_aware=True)
    database = client[f"workflow_test_{uuid4().hex}"]
    await init_beanie(
        database=database,
        document_models=ALL_DOCUMENT_MODELS,
    )
    yield database
    await client.drop_database(database.name)
    await client.close()


async def test_insights_totals_and_destination_drilldowns_agree(workflow_db):
    """Exercise the real Mongo expressions with heterogeneous imported values."""
    from analytics.services.dashboard_service import DashboardService
    from analytics.services.drilldown_service import DrilldownService
    from analytics.services.trip_analytics_service import TripAnalyticsService

    rows = []
    for index, destination in enumerate(
        [
            "Home",
            {"formatted_address": "Home"},
            {"name": "Home", "address": "1 Main St"},
            "Home Depot",
            None,
        ]
    ):
        rows.append(
            {
                "transactionId": f"insight-{index}",
                "source": "bouncie",
                "startTime": datetime(2026, 9, 8, 2, tzinfo=UTC),
                "endTime": datetime(2026, 9, 8, 3, tzinfo=UTC),
                "startTimeZone": "America/Denver",
                "endTimeZone": "America/Denver",
                "destination": destination,
                "distance": "5",
                "fuelConsumed": 0.25,
            }
        )
    rows.extend(
        [
            {**rows[0], "transactionId": "invalid", "invalid": True, "distance": 900},
            {**rows[0], "transactionId": "inactive", "inactive": True, "distance": 800},
        ]
    )
    await workflow_db.trips.insert_many(rows)
    insights = await DashboardService.get_driving_insights({}, include_movement=False)
    analytics = await TripAnalyticsService.get_trip_analytics({})
    trips = await DrilldownService.get_drilldown_trips({}, "trips", destination="Home")
    assert insights["total_trips"] == 5
    assert insights["total_distance"] == 25
    assert sum(day["distance"] for day in analytics["daily_distances"]) == 25
    assert analytics["daily_distances"][0]["date"] == "2026-09-07"
    assert insights["records"]["max_day_trips"]["date"] == "2026-09-07"
    assert insights["records"]["longest_trip"]["recorded_at"] == "2026-09-07"
    assert insights["most_visited"]["location"] == "Home"
    assert insights["most_visited"]["count"] == len(trips) == 3
    assert {trip["transactionId"] for trip in trips} == {
        "insight-0",
        "insight-1",
        "insight-2",
    }


@pytest.fixture
async def area_and_trip(workflow_db, monkeypatch):
    area = CoverageArea(
        display_name="Workflow test area",
        status="ready",
        coverage_matching_version=MATCHING_VERSION,
        total_segments=1,
        total_length_miles=1.0,
        driveable_length_miles=1.0,
    )
    await area.insert()
    segment_id = f"{area.id}-1-0"
    await Street(
        area_id=area.id,
        area_version=1,
        segment_id=segment_id,
        length_miles=1,
        geometry={"type": "LineString", "coordinates": [[-107, 39], [-107, 39.01]]},
    ).insert()
    trip = Trip(
        transactionId=uuid4().hex,
        source="bouncie",
        startTime=datetime(2026, 9, 1, 12, tzinfo=UTC),
        endTime=datetime(2026, 9, 1, 13, tzinfo=UTC),
    )
    await trip.insert()
    from street_coverage.intelligence import CoverageIntelligenceService

    monkeypatch.setattr(
        CoverageIntelligenceService, "reconcile_historical_trip", AsyncMock()
    )
    return area, trip, segment_id


async def test_insight_recap_handles_partial_measurements_and_local_days(workflow_db):
    from analytics.services.dashboard_service import DashboardService
    from analytics.services.drilldown_service import DrilldownService
    from analytics.services.time_analytics_service import TimeAnalyticsService
    from core.trip_query_spec import TripQuerySpec

    base = {
        "source": "bouncie",
        "imei": "one",
        "startTime": datetime(2026, 9, 8, 5, 50, tzinfo=UTC),
        "endTime": datetime(2026, 9, 8, 6, 10, tzinfo=UTC),
        "startTimeZone": "-0600",
        "endTimeZone": "-0600",
        "startLocation": {"name": "Start"},
        "destination": {"formattedAddress": " N/A ", "name": " Home "},
    }
    samples = [
        ("4", "0.5"),
        (5, None),
        (0, 0),
        (None, 1),
        (-3, 0.5),
        ("bad", -1),
        (False, None),
        (9, 0.5),
    ]
    rows = [
        {
            **base,
            "transactionId": f"trip-{index}",
            "distance": distance,
            "fuelConsumed": fuel,
        }
        for index, (distance, fuel) in enumerate(samples)
    ]
    rows[2]["endTime"] = None
    rows[3]["destination"] = "undefined"
    rows[4]["destination"] = None
    rows[5]["destination"] = {"formatted_address": " ", "label": "null"}
    await workflow_db.trips.insert_many(
        [
            *rows,
            {**rows[0], "transactionId": "other", "imei": "two"},
            {**rows[0], "transactionId": "next", "startTimeZone": "UTC"},
        ]
    )
    query = TripQuerySpec(
        start_date="2026-09-07", end_date="2026-09-07", imei="one"
    ).to_mongo_query()
    report = await DashboardService.get_driving_insights(
        query, include_patterns=True, day_log=True, include_movement=False
    )
    assert report["total_trips"] == len(report["day_log"]) == 8
    assert report["day_log"][0]["origin"] == "Start"
    assert report["duration_count"] == 7
    assert report["total_duration_seconds"] == 8400
    assert report["distance_count"] == 4
    assert (
        report["total_distance"]
        == report["records"]["max_day_distance"]["distance"]
        == 18
    )
    assert report["median_distance"] == 4.5
    assert report["short_trip_count"] == 2
    assert report["short_distance"] == 4
    assert report["fuel_distance"] == 13
    assert report["fuel_consumed_for_mpg"] == 1
    assert report["total_fuel_consumed"] == 2.5
    assert report["reported_fuel_count"] == 4
    assert report["fuel_trip_count"] == 2
    assert report["records"]["longest_trip"]["transactionId"] == "trip-7"
    assert report["patterns"]["daily_distances"] == [
        {"date": "2026-09-07", "count": 8, "distance": 18, "distance_count": 4}
    ]
    assert report["patterns"]["time_distribution"] == [{"hour": 23, "count": 8}]
    assert len(report["top_destinations"]) == 1
    place = report["top_destinations"][0]
    assert (
        place["location"],
        place["visits"],
        place["visit_days"],
        place["last_start_date"],
    ) == ("Home", 5, 1, "2026-09-07")
    for kind, count in [
        ("mpg", 2),
        ("fuel", 4),
        ("duration", 7),
        ("distance", 4),
        ("short", 2),
    ]:
        trips = await DrilldownService.get_drilldown_trips(query, kind)
        assert len(trips) == count
    page = await TimeAnalyticsService.get_time_period_trips(
        query, "cell", 23, day_value=1, offset=2, limit=2
    )
    assert [trip["transactionId"] for trip in page] == ["trip-2", "trip-3"]
    empty = await DashboardService.get_driving_insights(
        {"imei": "absent"}, include_movement=False, include_patterns=True
    )
    assert empty["total_trips"] == 0
    assert empty["median_distance"] is None
    assert empty["patterns"]["daily_distances"] == []


async def test_failed_event_write_rolls_back_streets_and_totals(
    area_and_trip, monkeypatch
):
    area, trip, segment_id = area_and_trip
    original = CoverageDriveEvent.insert
    monkeypatch.setattr(
        CoverageDriveEvent,
        "insert",
        AsyncMock(side_effect=RuntimeError("crash before event write")),
    )
    with pytest.raises(RuntimeError, match="crash"):
        await trip_credit.credit_trip_area(
            trip.model_dump(),
            trip.id,
            area.id,
            {segment_id: {"intervals": [[0, 1]], "max_offset_meters": 0}},
            "regular",
        )
    assert await CoverageState.find({"area_id": area.id}).count() == 0
    assert (await CoverageArea.get(area.id)).driven_segments == 0
    monkeypatch.setattr(CoverageDriveEvent, "insert", original)
    await trip_credit.credit_trip_area(
        trip.model_dump(),
        trip.id,
        area.id,
        {segment_id: {"intervals": [[0, 1]], "max_offset_meters": 0}},
        "regular",
    )
    assert (await CoverageArea.get(area.id)).driven_segments == 1


async def test_projection_failure_replays_original_credit_without_double_count(
    area_and_trip, monkeypatch
):
    area, trip, segment_id = area_and_trip
    from street_coverage.intelligence import CoverageIntelligenceService

    monkeypatch.setattr(
        CoverageIntelligenceService,
        "reconcile_historical_trip",
        AsyncMock(side_effect=[RuntimeError("projection unavailable"), None]),
    )
    with pytest.raises(RuntimeError, match="projection"):
        await trip_credit.credit_trip_area(
            trip.model_dump(),
            trip.id,
            area.id,
            {segment_id: {"intervals": [[0, 1]], "max_offset_meters": 0}},
            "regular",
        )
    assert (await CoverageArea.get(area.id)).driven_segments == 1
    await trip_credit.credit_trip_area(
        trip.model_dump(),
        trip.id,
        area.id,
        {segment_id: {"intervals": [[0, 1]], "max_offset_meters": 0}},
        "regular",
    )
    assert (await CoverageArea.get(area.id)).driven_segments == 1
    assert await CoverageDriveEvent.find_all().count() == 1
    from street_coverage.intelligence import CoverageIntelligenceService

    assert CoverageIntelligenceService.reconcile_historical_trip.await_args.kwargs[
        "newly_driven_segment_ids"
    ] == [segment_id]


async def test_concurrent_trips_credit_shared_street_once(area_and_trip):
    area, trip, segment_id = area_and_trip
    other = Trip(
        transactionId=uuid4().hex,
        source="bouncie",
        startTime=trip.startTime,
        endTime=trip.endTime,
    )
    await other.insert()
    await asyncio.gather(
        *(
            trip_credit.credit_trip_area(
                item.model_dump(),
                item.id,
                area.id,
                {segment_id: {"intervals": [[0, 1]], "max_offset_meters": 0}},
                "regular",
            )
            for item in [trip, other]
        )
    )
    refreshed = await CoverageArea.get(area.id)
    assert refreshed.driven_segments == 1
    assert refreshed.driven_length_miles == 1
    events = await CoverageDriveEvent.find_all().to_list()
    assert len(events) == 2
    assert sum(len(event.newly_driven_segment_ids) for event in events) == 1


async def test_inventory_rebuild_publication_rolls_back_and_preserves_owner_decisions(
    area_and_trip, monkeypatch, tmp_path
):
    from core import coverage
    from street_coverage.projection import set_manual_status

    area, trip, segment_id = area_and_trip
    street = await Street.find_one({"segment_id": segment_id})
    await area.set({"bounding_box": [-107.1, 38.9, -106.9, 39.1]})
    await trip.set({"matchedGps": street.geometry, "matchStatus": "matched:linestring"})
    # Exercise the real Mongo geo query and the interval matcher before rebuilding.
    await coverage.backfill_coverage_for_area(area.id, trip_mode="matched")
    assert (await CoverageArea.get(area.id)).driven_length_miles == pytest.approx(1)
    await set_manual_status(area.id, [segment_id], "undriven")
    replacement_id = f"{area.id}-2-0"
    await Street(
        area_id=area.id,
        area_version=2,
        segment_id=replacement_id,
        length_miles=1,
        geometry=street.geometry,
    ).insert()
    project = coverage.project_segments
    monkeypatch.setattr(
        coverage,
        "project_segments",
        AsyncMock(side_effect=RuntimeError("publish crash")),
    )
    with pytest.raises(RuntimeError, match="publish crash"):
        await coverage.backfill_coverage_for_area(
            area.id, trip_mode="matched", inventory_version=2
        )
    assert (await CoverageArea.get(area.id)).area_version == 1
    assert await CoverageDriveEvent.find({"area_version": 2}).count() == 0
    assert (await CoverageState.find_one({"segment_id": segment_id})).manually_marked
    monkeypatch.setattr(coverage, "project_segments", project)
    await coverage.backfill_coverage_for_area(
        area.id, trip_mode="matched", inventory_version=2
    )
    current = await CoverageArea.get(area.id)
    assert current.area_version == 2
    assert current.driven_length_miles == 0
    state = await CoverageState.find_one({"segment_id": replacement_id})
    assert state.manually_marked
    assert state.status == "undriven"
    assert await CoverageState.find({"segment_id": segment_id}).count() == 0
    from street_coverage.maintenance import audit_area, backup_areas

    assert (await audit_area(current))["consistent"]
    manifest = await backup_areas([current], tmp_path / "coverage-backup")
    import json

    contents = json.loads(manifest.read_text())
    assert contents["collections"]["coverage_state"]["documents"] == 1
    assert "trips" not in contents["collections"]
    assert manifest.stat().st_mode & 0o777 == 0o600


async def save_route(area, *, cluster=False, coordinates=None):
    task_id = uuid4().hex
    job = Job(
        job_type="optimal_route", task_id=task_id, area_id=area.id, status="running"
    )
    await job.insert()
    result = await complete_generated_route(
        task_id=task_id,
        area_id=area.id,
        area_version=area.area_version,
        journal_revision=area.journal_revision,
        segment_ids={"cluster-street"} if cluster else None,
        start_coords=None,
        result={
            "status": "success",
            "coordinates": coordinates or [[-107, 39], [-107, 39.01]],
            "total_distance_m": 1609.344,
        },
    )
    return job, result


async def test_cluster_preview_task_result_and_export_keep_exact_identity(
    area_and_trip,
):
    area, _, _ = area_and_trip
    _, full = await save_route(area)
    job, cluster = await save_route(
        area, cluster=True, coordinates=[[-108, 40], [-108, 40.01]]
    )
    assert str((await CoverageArea.get(area.id)).optimal_route_id) == full["route_id"]
    task_result = await get_optimal_route_result(job.task_id)
    assert task_result["route_id"] == cluster["route_id"]
    from beanie import PydanticObjectId

    loaded = await get_generated_route(PydanticObjectId(cluster["route_id"]))
    assert loaded["coordinates"] == cluster["coordinates"]
    response = await export_route_by_id(PydanticObjectId(cluster["route_id"]))
    import xml.etree.ElementTree as ET

    points = ET.fromstring(response.body).findall(".//{*}trkpt")
    assert [
        [float(point.attrib["lon"]), float(point.attrib["lat"])] for point in points
    ] == cluster["coordinates"]


async def test_route_completion_write_failure_rolls_back_result_and_pointer(
    area_and_trip, monkeypatch
):
    area, _, _ = area_and_trip
    collection = Job.get_pymongo_collection()
    original = collection.update_one
    monkeypatch.setattr(
        collection,
        "update_one",
        AsyncMock(side_effect=RuntimeError("completion write failed")),
    )
    with pytest.raises(RuntimeError, match="completion write"):
        await save_route(area)
    assert await GeneratedRoute.find_all().count() == 0
    assert (await CoverageArea.get(area.id)).optimal_route_id is None
    assert (await Job.find_one({"area_id": area.id})).status == "running"
    monkeypatch.setattr(collection, "update_one", original)


async def test_route_is_not_published_until_transaction_commits(
    area_and_trip, monkeypatch
):
    area, _, _ = area_and_trip
    entered, release = asyncio.Event(), asyncio.Event()
    original = GeneratedRoute.insert

    async def delayed_insert(self, **kwargs):
        await original(self, **kwargs)
        entered.set()
        await release.wait()
        return self

    monkeypatch.setattr(GeneratedRoute, "insert", delayed_insert)
    task = asyncio.create_task(save_route(area))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert await GeneratedRoute.find_all().count() == 0
        assert (await Job.find_one({"area_id": area.id})).status == "running"
    finally:
        release.set()
        await task
    assert await GeneratedRoute.find_all().count() == 1


async def test_replay_deletion_and_rebuilt_area_keep_routes_consistent(area_and_trip):
    from beanie import PydanticObjectId

    area, _, _ = area_and_trip
    job, first = await save_route(area)
    again = await complete_generated_route(
        task_id=job.task_id,
        area_id=area.id,
        area_version=1,
        journal_revision=0,
        segment_ids=None,
        start_coords=None,
        result={"coordinates": [[0, 0], [1, 1]]},
    )
    assert again["route_id"] == first["route_id"]
    assert again["coordinates"] == first["coordinates"]
    _, second = await save_route(area)
    await delete_generated_route(PydanticObjectId(first["route_id"]))
    assert str((await CoverageArea.get(area.id)).optimal_route_id) == second["route_id"]
    await area.set({"area_version": 2})
    with pytest.raises(HTTPException) as exc:
        await get_generated_route(PydanticObjectId(second["route_id"]))
    assert exc.value.status_code == 409


async def test_mcp_analytics_joins_quality_and_independent_traversals(
    workflow_db, monkeypatch
):
    from db.models import (
        CityBoundary,
        CityVisitedCache,
        GasFillup,
        Place,
        RecurringRoute,
        Vehicle,
    )
    from every_street_mcp import server
    from every_street_mcp.analysis import Query
    from every_street_mcp.coverage import traversal_stats
    from every_street_mcp.quality import quality_report
    from every_street_mcp.regions import region_trips

    monkeypatch.setattr(server, "_start_tool", AsyncMock(return_value=0))
    monkeypatch.setattr(server, "_audit", AsyncMock())
    car = await Vehicle(
        imei="private-device", custom_name="Example", make="Nissan"
    ).insert()
    site = await Place(name="Studio").insert()
    route = await RecurringRoute(
        route_key="route",
        route_signature="test",
        auto_name="To work",
        is_recurring=True,
        trip_count=3,
    ).insert()
    await RecurringRoute(
        route_key="retired", route_signature="old", is_active=False, is_recurring=True
    ).insert()
    active = (await server.analyze_recurring_routes(limit=1)).structuredContent
    assert active["total"] == 1
    assert active["routes"][0]["id"] == str(route.id)
    assert (
        await server.analyze_recurring_routes(include_inactive=True, limit=1)
    ).structuredContent["next_offset"] == 1
    when = datetime(2026, 1, 2, 6, 30, tzinfo=UTC)
    track = {"type": "LineString", "coordinates": [[-100, 35], [-100.01, 35]]}
    trip = await Trip(
        transactionId="one",
        imei=car.imei,
        startTime=when,
        endTime=when + timedelta(minutes=5),
        destinationPlaceId=str(site.id),
        gps=track,
        distance=2,
        recurringRouteId=route.id,
        startOdometer=1100,
        endOdometer=1102,
    ).insert()
    await Trip(
        transactionId="two",
        imei=car.imei,
        startTime=when + timedelta(hours=8),
        endTime=when + timedelta(hours=9),
        startPlaceId=str(site.id),
        distance=3,
    ).insert()
    await Trip(
        transactionId="inactive",
        imei=car.imei,
        inactive=True,
        startTime=when,
        distance=4,
    ).insert()
    found = (
        await server.find_trips(
            start="2026-01-01",
            end="2026-01-01",
            destination="studio",
            vehicle_id=str(car.id),
        )
    ).structuredContent
    assert [r["destination_name"] for r in found["trips"]] == ["Studio"]
    plan = Query.model_validate(
        {
            "joins": ["route", "destination", "vehicle"],
            "group_by": ["route.display_name", "destination.name"],
            "metrics": [{"op": "sum", "field": "distance_miles", "alias": "miles"}],
        }
    )
    result = (
        await server.query_driving_data(
            "trips", plan, start="2026-01-01", end="2026-01-01"
        )
    ).structuredContent
    assert result["rows"] == [
        {"route.display_name": "To work", "destination.name": "Studio", "miles": 2}
    ]
    assert "private-device" not in str(result)
    visit = (await server.get_visit_history(site_id=str(site.id))).structuredContent
    assert visit["summary"]["paired_visits"] == 1
    assert visit["rows"][0]["overnight"]
    await GasFillup(
        imei=car.imei,
        fillup_time=when + timedelta(minutes=6),
        odometer=1002,
        odometer_source="manual",
    ).insert()
    odometer = (
        await server.get_vehicle_history(
            view="odometer", vehicle_id=str(car.id), at="2026-01-02T06:36:00Z"
        )
    ).structuredContent
    assert odometer["estimate"]["estimated_miles"] == 1002
    area = await CoverageArea(display_name="Area").insert()
    await CoverageDriveEvent(
        area_id=area.id,
        area_version=1,
        trip_id=trip.id,
        driven_at=when,
        segment_ids=["s", "t"],
        segment_intervals={"s": [[0, 1]], "t": [[0, 0.5]]},
    ).insert()
    stats = await traversal_stats(area.id, 1, ["s"])
    assert list(stats) == ["s"]
    assert stats["s"]["trip_count"] == 1
    report = await quality_report()
    assert not report["ok"]
    assert report["data"]["unassigned_since_last_assignment"] == 1
    assert report["data"]["trips"] == 2
    assert report["data"]["with_samples"] == 0
    polygon = {
        "type": "Polygon",
        "coordinates": [
            [
                [-100.2, 34.8],
                [-99.8, 34.8],
                [-99.8, 35.2],
                [-100.2, 35.2],
                [-100.2, 34.8],
            ]
        ],
    }
    await CityBoundary(
        id="town", name="Town", state_fips="40", geometry=polygon
    ).insert()
    await CityVisitedCache(cities={"town": {"tripCount": 1, "miles": 0.56}}).insert()
    areas = (
        await server.explore_geography(
            "city", sort="nearest", longitude=-100, latitude=35
        )
    ).structuredContent
    assert areas["rows"][0]["visit_count"] == 1
    inside = await region_trips(polygon)
    assert len(inside) == 1
    assert inside[0]["trip_id"] == str(trip.id)
    assert inside[0]["miles"] > 0


async def test_mcp_area_history_replays_published_partial_credit(
    area_and_trip, monkeypatch
):
    from every_street_mcp import server
    from street_coverage.journal import rebuild_journal_rollup

    area, trip, sid = area_and_trip
    monkeypatch.setattr(server, "_start_tool", AsyncMock(return_value=0))
    monkeypatch.setattr(server, "_audit", AsyncMock())
    await trip_credit.credit_trip_area(
        trip.model_dump(),
        trip.id,
        area.id,
        {sid: {"intervals": [[0, 0.5]], "max_offset_meters": 0}},
        "regular",
    )
    await rebuild_journal_rollup(area.id)
    result = (
        await server.get_coverage_history(
            str(area.id), start="2026-09-01", end="2026-09-01"
        )
    ).structuredContent
    assert result["before"]["percentage"] == 0
    assert result["after"]["percentage"] == pytest.approx(50)
    assert result["new_miles"] == pytest.approx(0.5)
    assert result["rows"][0]["trip_id"] == str(trip.id)
    assert result["rows"][0]["new_segment_ids"] == [sid]
    result = (
        await server.query_driving_data("segments", area_id=str(area.id))
    ).structuredContent
    assert result["rows"][0]["trip_count"] == 1
    assert result["rows"][0]["first_traversal"] == result["rows"][0]["last_traversal"]


async def test_rematch_refreshes_border_evidence_and_publishes_consistent_journal(
    area_and_trip,
):
    from core.coverage import backfill_coverage_for_area, update_coverage_for_trip
    from street_coverage.maintenance import audit_area

    area, trip, segment_id = area_and_trip
    await area.set({"bounding_box": [-107, 39, -106.9, 39.01]})
    # Four meters outside the area, alongside a road on the west boundary.
    await trip.set(
        {
            "matchStatus": "matched:linestring",
            "matchedGps": {
                "type": "LineString",
                "coordinates": [[-107.00005, 39], [-107.00005, 39.005]],
            },
        }
    )
    await update_coverage_for_trip(trip.model_dump(), trip.id, "both")
    event = await CoverageDriveEvent.find_one({"trip_id": trip.id})
    assert event.segment_ids == [segment_id]
    assert event.segment_intervals[segment_id][0][1] == pytest.approx(0.5, abs=0.0001)
    await event.set(
        {"input_revision": "superseded", "segment_intervals": {segment_id: [[0, 1]]}}
    )
    await backfill_coverage_for_area(area.id, trip_mode="both")
    audit = await audit_area(await CoverageArea.get(area.id))
    assert audit["consistent"], audit["errors"]
    assert audit["journal_miles"] == pytest.approx(0.5, abs=0.0001)
    assert audit["area_version"] == area.area_version
