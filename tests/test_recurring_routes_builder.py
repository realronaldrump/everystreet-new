from datetime import UTC, datetime, timedelta

import pytest
from db_helpers import init_mock_beanie

from db.models import GasFillup, Job, Place, RecurringRoute, Trip, Vehicle
from recurring_routes.models import BuildRecurringRoutesRequest
from recurring_routes.services.builder import RecurringRoutesBuilder
from recurring_routes.services.fingerprint import compute_route_signature

_DEFAULT_GPS = object()


@pytest.fixture
async def routes_beanie_db():
    return await init_mock_beanie(Trip, RecurringRoute, Job, GasFillup, Vehicle, Place)


def _gps_linestring(coords: list[list[float]]) -> dict:
    return {"type": "LineString", "coordinates": coords}


def _point(coord: list[float]) -> dict:
    return {"type": "Point", "coordinates": coord}


async def _insert_trip(
    *,
    transaction_id: str,
    start_time: datetime,
    coords: list[list[float]],
    distance_miles: float,
    duration_sec: float,
    imei: str = "imei-1",
    invalid: bool | None = None,
    gps: dict | None | object = _DEFAULT_GPS,
    matched_gps: dict | None = None,
    start_place_id: str | None = None,
    destination_place_id: str | None = None,
) -> None:
    trip_data = {
        "transactionId": transaction_id,
        "imei": imei,
        "startTime": start_time,
        "endTime": start_time + timedelta(seconds=int(duration_sec)),
        "duration": duration_sec,
        "distance": distance_miles,
        "gps": _gps_linestring(coords) if gps is _DEFAULT_GPS else gps,
        "matchedGps": matched_gps,
        "startGeoPoint": _point(coords[0]),
        "destinationGeoPoint": _point(coords[-1]),
        "invalid": invalid,
    }
    if start_place_id:
        trip_data["startPlaceId"] = start_place_id
    if destination_place_id:
        trip_data["destinationPlaceId"] = destination_place_id
    trip = Trip(**trip_data)
    await trip.insert()


@pytest.mark.asyncio
async def test_builder_creates_routes_and_assigns_trips(routes_beanie_db) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)

    route1_coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]
    route2_coords = [[0.01, 0.001], [0.03, 0.0], [0.06, 0.02]]

    for i in range(3):
        await _insert_trip(
            transaction_id=f"r1-{i}",
            start_time=now - timedelta(days=i),
            coords=route1_coords,
            distance_miles=10.2,
            duration_sec=900,
            imei="imei-1",
        )

    for i in range(2):
        await _insert_trip(
            transaction_id=f"r2-{i}",
            start_time=now - timedelta(days=10 + i),
            coords=route2_coords,
            distance_miles=5.2,
            duration_sec=600,
            imei="imei-2",
        )

    # Invalid trips should be excluded from clustering + assignment.
    await _insert_trip(
        transaction_id="invalid-0",
        start_time=now - timedelta(days=2),
        coords=route1_coords,
        distance_miles=10.2,
        duration_sec=900,
        imei="imei-1",
        invalid=True,
    )

    builder = RecurringRoutesBuilder()
    result = await builder.run(
        job_id="test-job-1",
        request=BuildRecurringRoutesRequest(),
    )
    assert result["status"] == "success"

    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 2

    route1 = next(r for r in routes if r.trip_count == 3)
    route2 = next(r for r in routes if r.trip_count == 2)

    assert route1.is_recurring is True
    assert route2.is_recurring is False

    trip = await Trip.find_one(Trip.transactionId == "r1-0")
    assert trip is not None
    assert trip.recurringRouteId == route1.id

    trip = await Trip.find_one(Trip.transactionId == "r2-0")
    assert trip is not None
    assert trip.recurringRouteId == route2.id

    invalid_trip = await Trip.find_one(Trip.transactionId == "invalid-0")
    assert invalid_trip is not None
    assert invalid_trip.recurringRouteId is None


@pytest.mark.asyncio
async def test_builder_preserves_user_fields_across_rebuild(routes_beanie_db) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]

    for i in range(3):
        await _insert_trip(
            transaction_id=f"r1-{i}",
            start_time=now - timedelta(days=i),
            coords=coords,
            distance_miles=10.2,
            duration_sec=900,
            imei="imei-1",
        )

    builder = RecurringRoutesBuilder()
    await builder.run(job_id="test-job-1", request=BuildRecurringRoutesRequest())

    route = await RecurringRoute.find_one({})
    assert route is not None

    route.name = "My commute"
    route.color = "#ff0000"
    route.is_pinned = True
    route.is_hidden = True
    await route.save()

    await builder.run(job_id="test-job-2", request=BuildRecurringRoutesRequest())

    refreshed = await RecurringRoute.get(route.id)
    assert refreshed is not None
    assert refreshed.name == "My commute"
    assert refreshed.color == "#ff0000"
    assert refreshed.is_pinned is True
    assert refreshed.is_hidden is True


@pytest.mark.asyncio
async def test_builder_unsets_recurring_route_id_for_ineligible_trips(
    routes_beanie_db,
) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]

    for i in range(3):
        await _insert_trip(
            transaction_id=f"r1-{i}",
            start_time=now - timedelta(days=i),
            coords=coords,
            distance_miles=10.2,
            duration_sec=900,
            imei="imei-1",
        )

    builder = RecurringRoutesBuilder()
    await builder.run(job_id="test-job-1", request=BuildRecurringRoutesRequest())

    trips_coll = Trip.get_pymongo_collection()
    raw_before = await trips_coll.find_one({"transactionId": "r1-0"})
    assert raw_before is not None
    assert "recurringRouteId" in raw_before

    trip = await Trip.find_one(Trip.transactionId == "r1-0")
    assert trip is not None
    trip.invalid = True
    await trip.save()

    await builder.run(job_id="test-job-2", request=BuildRecurringRoutesRequest())

    raw_after = await trips_coll.find_one({"transactionId": "r1-0"})
    assert raw_after is not None
    assert "recurringRouteId" not in raw_after


@pytest.mark.asyncio
async def test_builder_clusters_trips_with_matched_gps_only(routes_beanie_db) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    matched_coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]

    for i in range(2):
        await _insert_trip(
            transaction_id=f"matched-{i}",
            start_time=now - timedelta(days=i),
            coords=matched_coords,
            distance_miles=10.0,
            duration_sec=900,
            gps=None,
            matched_gps=_gps_linestring(matched_coords),
        )

    builder = RecurringRoutesBuilder()
    result = await builder.run(
        job_id="test-job-matched-only",
        request=BuildRecurringRoutesRequest(),
    )

    assert result["status"] == "success"
    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 1
    assert routes[0].trip_count == 2
    assert routes[0].geometry == _gps_linestring(matched_coords)


@pytest.mark.asyncio
async def test_builder_default_assigns_single_trip_routes(routes_beanie_db) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]

    await _insert_trip(
        transaction_id="single-0",
        start_time=now,
        coords=coords,
        distance_miles=8.5,
        duration_sec=720,
    )

    builder = RecurringRoutesBuilder()
    result = await builder.run(
        job_id="test-job-single-default",
        request=BuildRecurringRoutesRequest(),
    )

    assert result["status"] == "success"
    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 1
    assert routes[0].trip_count == 1
    assert routes[0].is_recurring is False

    trip = await Trip.find_one(Trip.transactionId == "single-0")
    assert trip is not None
    assert trip.recurringRouteId == routes[0].id


@pytest.mark.asyncio
async def test_builder_resolves_missing_endpoint_place_ids_before_fingerprinting(
    routes_beanie_db,
) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    coords = [[-122.401, 37.790], [-122.398, 37.786], [-122.394, 37.781]]

    start_place = Place(name="Home", geometry=_point(coords[0]), created_at=now)
    await start_place.insert()
    end_place = Place(name="Office", geometry=_point(coords[-1]), created_at=now)
    await end_place.insert()

    await _insert_trip(
        transaction_id="place-tagged",
        start_time=now,
        coords=coords,
        distance_miles=8.0,
        duration_sec=900,
        start_place_id=str(start_place.id),
        destination_place_id=str(end_place.id),
    )
    await _insert_trip(
        transaction_id="place-resolved",
        start_time=now - timedelta(days=1),
        coords=coords,
        distance_miles=8.0,
        duration_sec=900,
    )

    result = await RecurringRoutesBuilder().run(
        job_id="test-job-place-resolution",
        request=BuildRecurringRoutesRequest(),
    )

    assert result["status"] == "success"
    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 1
    assert routes[0].trip_count == 2
    assert routes[0].start_place_id == str(start_place.id)
    assert routes[0].end_place_id == str(end_place.id)


@pytest.mark.asyncio
async def test_builder_fuzzy_merges_neighbor_waypoint_cells(
    routes_beanie_db,
) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    base = [[0.0, 0.0], [0.001, 0.001], [0.002, 0.0]]
    shifted = [[0.0, 0.0], [0.00125, 0.001], [0.002, 0.0]]
    request = BuildRecurringRoutesRequest(
        waypoint_cell_size_m=25,
        endpoint_merge_tolerance_m=50,
        waypoint_merge_cell_tolerance=2,
        distance_merge_tolerance_miles=1.0,
    )
    params = request.model_dump()

    assert compute_route_signature(
        {"gps": _gps_linestring(base), "distance": 1.0}, params
    )
    assert compute_route_signature(
        {"gps": _gps_linestring(base), "distance": 1.0},
        params,
    ) != compute_route_signature(
        {"gps": _gps_linestring(shifted), "distance": 1.0},
        params,
    )

    await _insert_trip(
        transaction_id="fuzzy-a",
        start_time=now,
        coords=base,
        distance_miles=1.0,
        duration_sec=300,
    )
    await _insert_trip(
        transaction_id="fuzzy-b",
        start_time=now - timedelta(days=1),
        coords=shifted,
        distance_miles=1.0,
        duration_sec=310,
    )

    result = await RecurringRoutesBuilder().run(
        job_id="test-job-fuzzy-merge",
        request=request,
    )

    assert result["status"] == "success"
    assert result["merged_groups"] == 1
    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 1
    assert routes[0].trip_count == 2


@pytest.mark.asyncio
async def test_builder_preserves_custom_fields_when_route_key_changes(
    routes_beanie_db,
) -> None:
    now = datetime(2026, 2, 10, tzinfo=UTC)
    coords = [[0.001, 0.001], [0.02, 0.02], [0.05, 0.05]]

    for i in range(3):
        await _insert_trip(
            transaction_id=f"stable-route-{i}",
            start_time=now - timedelta(days=i),
            coords=coords,
            distance_miles=10.2,
            duration_sec=900,
        )

    builder = RecurringRoutesBuilder()
    await builder.run("test-job-custom-v2", BuildRecurringRoutesRequest())
    route = await RecurringRoute.find_one({})
    assert route is not None
    original_id = route.id

    route.name = "My commute"
    route.color = "#00aa88"
    route.is_pinned = True
    route.is_hidden = True
    await route.save()

    await builder.run(
        "test-job-custom-v3",
        BuildRecurringRoutesRequest(algorithm_version=3),
    )

    routes = await RecurringRoute.find({}).to_list()
    assert len(routes) == 1
    refreshed = routes[0]
    assert refreshed.id == original_id
    assert refreshed.name == "My commute"
    assert refreshed.color == "#00aa88"
    assert refreshed.is_pinned is True
    assert refreshed.is_hidden is True


@pytest.mark.asyncio
async def test_stalled_route_job_does_not_block_manual_or_trip_refresh(
    routes_beanie_db,
):
    from recurring_routes.services.service import active_route_build

    past = datetime.now(UTC) - timedelta(days=1)
    await Job(
        job_type="recurring_routes_build",
        status="running",
        created_at=past,
        updated_at=past,
    ).insert()
    assert await active_route_build() is None
    current = await Job(job_type="recurring_routes_build", status="running").insert()
    assert (await active_route_build()).id == current.id


@pytest.mark.asyncio
async def test_assignment_uses_trip_primary_key_and_keeps_public_transaction_id(
    routes_beanie_db, monkeypatch
):
    from recurring_routes.services import builder

    await _insert_trip(
        transaction_id="public-trip",
        start_time=datetime.now(UTC),
        coords=[[1, 1], [1.1, 1.1], [1.2, 1.2]],
        distance_miles=20,
        duration_sec=1400,
    )
    trip = await Trip.find_one({"transactionId": "public-trip"})
    writes = []
    original = builder._bulk_update_many

    async def capture(collection, updates):
        writes.extend(selector for selector, _ in updates)
        return await original(collection, updates)

    monkeypatch.setattr(builder, "_bulk_update_many", capture)
    await RecurringRoutesBuilder().run("indexed", BuildRecurringRoutesRequest())
    assert len(writes) == 2
    assert all(w["_id"] == {"$in": [trip.id]} for w in writes)
    assert (await RecurringRoute.find_one({})).representative_trip_id == "public-trip"
