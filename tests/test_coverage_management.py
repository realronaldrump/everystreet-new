from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from beanie import PydanticObjectId
from coverage_helpers import area_with_streets, coverage_database, drive

from core.coverage import (
    _build_backfill_trip_query,
    backfill_coverage_for_area,
    update_coverage_for_trip,
)
from db.models import CoverageArea, CoverageDriveEvent, CoverageState, Job, Street, Trip
from street_coverage import ingestion as coverage_ingestion
from street_coverage.api.streets import get_street_detail
from street_coverage.projection import set_manual_status
from street_coverage.stats import update_area_stats


@pytest.fixture
async def coverage_db(monkeypatch):
    database = await coverage_database()
    from beanie import init_beanie

    from db.models import ALL_DOCUMENT_MODELS

    await init_beanie(database=database, document_models=ALL_DOCUMENT_MODELS)
    # Geometry itself is exercised by the real matcher. Mongo's spatial query
    # is covered in the replica-set suite, because mongomock has no geo index.
    monkeypatch.setattr(
        "core.coverage._build_backfill_trip_query",
        lambda *a, **kw: {
            "source": "bouncie",
            "invalid": {"$ne": True},
            "inactive": {"$ne": True},
        },
    )
    return database


async def test_historical_first_last_and_latest_trip_are_monotonic(coverage_db):
    area, ids = await area_with_streets([1])
    newer = await drive(area, {ids[0]: [[0, 1]]}, datetime(2025, 1, 2, tzinfo=UTC))
    await drive(area, {ids[0]: [[0, 1]]}, datetime(2025, 1, 1, tzinfo=UTC))
    state = await CoverageState.find_one({"segment_id": ids[0]})
    assert state.first_driven_at == datetime(2025, 1, 1, tzinfo=UTC)
    assert state.last_driven_at == datetime(2025, 1, 2, tzinfo=UTC)
    assert state.driven_by_trip_id == newer.id
    latest = await drive(area, {ids[0]: [[0, 1]]}, datetime(2025, 1, 3, tzinfo=UTC))
    state = await CoverageState.find_one({"segment_id": ids[0]})
    assert state.driven_by_trip_id == latest.id
    assert state.first_driven_at == datetime(2025, 1, 1, tzinfo=UTC)
    assert (await CoverageArea.get(area.id)).driven_segments == 1


async def test_unknown_manual_segments_are_rejected_instead_of_reported_saved(
    coverage_db,
):
    area, ids = await area_with_streets([1])
    with pytest.raises(ValueError, match="changed"):
        await set_manual_status(area.id, [ids[0], "missing"], "driven")
    assert await CoverageState.find_all().count() == 0


async def test_concurrent_first_drives_only_credit_one_street(coverage_db):
    area, ids = await area_with_streets([1])
    await asyncio.gather(*(drive(area, {ids[0]: [[0, 1]]}) for _ in range(6)))
    current = await CoverageArea.get(area.id)
    assert current.driven_segments == 1
    assert current.driven_length_miles == 1
    assert await CoverageDriveEvent.find_all().count() == 6


async def test_missing_area_is_an_explicit_error(coverage_db):
    with pytest.raises(ValueError, match="not found"):
        await set_manual_status(PydanticObjectId(), ["unknown"], "driven")


async def test_cancelling_batch_releases_pending_jobs_and_keeps_published_area(
    coverage_db,
):
    from street_coverage.api.jobs import cancel_job

    area, _ = await area_with_streets([1])
    parent = Job(job_type="coverage_recalculate_batch", status="running")
    await parent.insert()
    child = Job(
        job_type="area_rebuild",
        area_id=area.id,
        status="pending",
        metadata={"batch_job_id": str(parent.id)},
    )
    await child.insert()
    result = await cancel_job(str(parent.id))
    assert result["success"]
    assert (await Job.get(child.id)).status == "cancelled"
    assert (await CoverageArea.get(area.id)).status == "ready"


@pytest.mark.parametrize("trip_id", [None, "not-an-object-id", str(PydanticObjectId())])
async def test_update_coverage_for_trip_rejects_unpersisted_trip(coverage_db, trip_id):
    with pytest.raises(ValueError, match="persisted Bouncie"):
        await update_coverage_for_trip({"source": "bouncie"}, trip_id=trip_id)
    assert await CoverageState.find_all().count() == 0


async def test_manual_transitions_preserve_exact_counters_and_override(coverage_db):
    area, ids = await area_with_streets([1, 1])
    await set_manual_status(area.id, [ids[0]], "driven")
    assert (await CoverageArea.get(area.id)).coverage_percentage == 50
    await set_manual_status(area.id, [ids[0]], "undriveable")
    current = await CoverageArea.get(area.id)
    assert current.driven_length_miles == 0 and current.driveable_length_miles == 1
    await set_manual_status(area.id, [ids[0]], "undriven")
    current = await CoverageArea.get(area.id)
    assert current.driveable_length_miles == 2 and current.driven_segments == 0
    state = await CoverageState.find_one({"segment_id": ids[0]})
    assert state.manually_marked and state.status == "undriven"


async def _trace_trip(geometry, when, *, matched=None):
    trip = Trip(
        transactionId=str(PydanticObjectId()),
        source="bouncie",
        startTime=when,
        endTime=when,
        gps=geometry,
        matchedGps=matched,
        matchStatus="matched:linestring" if matched else None,
    )
    await trip.insert()
    return trip


async def test_backfill_sets_first_last_and_latest_trip(coverage_db):
    area, ids = await area_with_streets([1])
    geometry = (await Street.find_one({"segment_id": ids[0]})).geometry
    first = await _trace_trip(geometry, datetime(2025, 1, 1, tzinfo=UTC))
    last = await _trace_trip(geometry, datetime(2025, 1, 2, tzinfo=UTC))
    progress = []

    async def update(payload):
        progress.append(payload)

    await backfill_coverage_for_area(
        area.id, trip_mode="regular", progress_callback=update, progress_interval=1
    )
    state = await CoverageState.find_one({"segment_id": ids[0]})
    assert state.first_driven_at == first.endTime
    assert state.last_driven_at == last.endTime
    assert state.driven_by_trip_id == last.id
    assert progress[-1]["processed_trips"] == 2
    assert progress[-1]["matched_trips"] == 2
    assert (await CoverageArea.get(area.id)).driven_length_miles == pytest.approx(1)


async def test_interrupted_backfill_preserves_published_state_until_success(
    coverage_db,
):
    area, ids = await area_with_streets([1])
    geometry = (await Street.find_one({"segment_id": ids[0]})).geometry
    await _trace_trip(geometry, datetime(2025, 1, 1, tzinfo=UTC))
    await backfill_coverage_for_area(area.id, trip_mode="regular")
    before = (await CoverageArea.get(area.id)).driven_length_miles
    events = await CoverageDriveEvent.find_all().count()

    async def interrupted(_):
        raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        await backfill_coverage_for_area(
            area.id,
            trip_mode="regular",
            full=True,
            progress_callback=interrupted,
            progress_interval=1,
        )
    assert (await CoverageArea.get(area.id)).driven_length_miles == before
    assert await CoverageDriveEvent.find_all().count() == events
    assert await CoverageState.find_all().count() == 1
    await backfill_coverage_for_area(area.id, trip_mode="regular", full=True)
    assert (await CoverageArea.get(area.id)).driven_length_miles == before


async def test_full_backfill_retracts_deleted_trip_evidence(coverage_db):
    area, ids = await area_with_streets([1])
    geometry = (await Street.find_one({"segment_id": ids[0]})).geometry
    trip = await _trace_trip(geometry, datetime(2025, 1, 1, tzinfo=UTC))
    await backfill_coverage_for_area(area.id, trip_mode="regular")
    await trip.delete()
    await backfill_coverage_for_area(area.id, trip_mode="regular")
    assert await CoverageDriveEvent.find_all().count() == 0
    assert await CoverageState.find_all().count() == 0
    assert (await CoverageArea.get(area.id)).driven_length_miles == 0


async def test_street_detail_links_evidence_by_transaction_id(coverage_db):
    area, ids = await area_with_streets([1])
    trip = await drive(area, {ids[0]: [[0, 1]]})

    result = await get_street_detail(area.id, ids[0])

    assert result["evidence"]
    assert result["evidence"][0]["trip_id"] == trip.transactionId
    assert result["evidence"][0]["trip_id"] != str(trip.id)

    await trip.delete()
    orphaned_result = await get_street_detail(area.id, ids[0])
    assert orphaned_result["evidence"] == []


async def test_trip_moving_outside_rebuild_area_queues_refresh_of_first_evidence(
    coverage_db, monkeypatch
):
    from tasks.street_coverage import run_area_backfill_job
    from trips.pipeline import TripPipeline, TripProcessingRequest
    from trips.services.inactive_trip_service import InactiveTripService

    monkeypatch.setenv("COVERAGE_TRIP_MODE", "regular")
    enqueue = AsyncMock(return_value="coverage-followup")
    monkeypatch.setattr(coverage_ingestion, "_enqueue_pipeline_job", enqueue)
    pipeline = TripPipeline()
    monkeypatch.setattr(pipeline, "_enqueue_geo_coverage_sync_for_ingest", AsyncMock())
    area, ids = await area_with_streets([1])
    other_area, _ = await area_with_streets([1])
    geometry = (await Street.find_one({"segment_id": ids[0]})).geometry
    trip = await _trace_trip(geometry, datetime(2025, 1, 1, tzinfo=UTC))
    replacement = {
        "transactionId": trip.transactionId,
        "startTime": "2025-01-01T00:00:00Z",
        "endTime": "2025-01-01T00:10:00Z",
        "gps": {
            "type": "LineString",
            # Re-ingest replaces GPS only when the incoming trace has more points.
            "coordinates": [[-108, 38], [-108, 38.0005], [-108, 38.001]],
        },
    }
    changed = False

    async def move_trip_after_matching(_progress):
        nonlocal changed
        if changed:
            return
        changed = True
        assert await CoverageDriveEvent.find({"trip_id": trip.id}).count() == 0
        assert (await CoverageArea.get(area.id)).coverage_rebuild_token is not None
        updated = await pipeline.process_trip(
            TripProcessingRequest.bouncie_ingest(
                replacement,
                do_map_match=False,
                do_geocode=False,
                do_coverage=True,
                sync_mobility=False,
                bump_revision=False,
            )
        )
        assert updated is not None and updated.id == trip.id
        assert updated.gps == replacement["gps"]
        # No old event or current-trace intersection can make this outbox defer.
        assert updated.coverage_status == "complete", updated.coverage_error
        assert (await CoverageArea.get(area.id)).coverage_refresh_pending
        assert not (await CoverageArea.get(other_area.id)).coverage_refresh_pending

    await backfill_coverage_for_area(
        area.id,
        trip_mode="regular",
        progress_callback=move_trip_after_matching,
        progress_interval=1,
    )
    published = await CoverageArea.get(area.id)
    assert published.coverage_rebuild_token is None
    assert published.coverage_refresh_pending
    assert published.driven_length_miles == pytest.approx(1)
    assert await CoverageDriveEvent.find({"trip_id": trip.id}).count() == 1

    # Use the existing completion handoff, job creation, and worker pipeline.
    # Only the external ARQ enqueue is replaced by an in-memory test double.
    refresh = await InactiveTripService.consume_pending_coverage_refresh(area.id)
    assert refresh["queued"]
    enqueue.assert_awaited_once()
    await run_area_backfill_job(
        {}, str(area.id), refresh["job_id"], trip_mode="regular"
    )
    assert (await Job.get(PydanticObjectId(refresh["job_id"]))).status == "completed"
    current = await CoverageArea.get(area.id)
    assert not current.coverage_refresh_pending
    assert current.driven_length_miles == 0
    assert await CoverageDriveEvent.find({"trip_id": trip.id}).count() == 0
    assert await CoverageState.find({"area_id": area.id}).count() == 0
    assert (await Trip.get(trip.id)).coverage_status == "complete"


async def test_stats_refresh_recovers_missing_projection_from_valid_evidence(
    coverage_db,
):
    area, ids = await area_with_streets([1, 1])
    first = await drive(
        area, {ids[0]: [[0, 1]], ids[1]: [[0, 1]]}, datetime(2025, 1, 1, tzinfo=UTC)
    )
    latest = await drive(area, {ids[1]: [[0, 1]]}, datetime(2025, 1, 2, tzinfo=UTC))
    await CoverageState.find_all().delete()
    await update_area_stats(area.id)
    states = {
        state.segment_id: state for state in await CoverageState.find_all().to_list()
    }
    assert states[ids[0]].driven_by_trip_id == first.id
    assert states[ids[1]].driven_by_trip_id == latest.id
    assert (await CoverageArea.get(area.id)).driven_length_miles == 2


@pytest.mark.parametrize("mode,expected", [("regular", 0), ("matched", 1), ("both", 1)])
async def test_backfill_uses_selected_trace_and_best_mode_never_unions_conflicts(
    coverage_db, mode, expected
):
    area, ids = await area_with_streets([1, 1])
    streets = await Street.find({"area_id": area.id}).sort("segment_id").to_list()
    await _trace_trip(
        streets[0].geometry,
        datetime(2025, 1, 1, tzinfo=UTC),
        matched=streets[1].geometry,
    )
    await backfill_coverage_for_area(area.id, trip_mode=mode)
    assert {state.segment_id for state in await CoverageState.find_all().to_list()} == {
        ids[expected]
    }


async def test_matching_policy_change_replaces_previous_credit(coverage_db):
    area, ids = await area_with_streets([1, 1])
    streets = await Street.find({"area_id": area.id}).sort("segment_id").to_list()
    await _trace_trip(
        streets[0].geometry,
        datetime(2025, 1, 1, tzinfo=UTC),
        matched=streets[1].geometry,
    )
    await backfill_coverage_for_area(area.id, trip_mode="regular")
    await backfill_coverage_for_area(area.id, trip_mode="matched")
    assert {state.segment_id for state in await CoverageState.find_all().to_list()} == {
        ids[1]
    }
    assert (await CoverageArea.get(area.id)).driven_length_miles == 1


async def test_bbox_query_has_unambiguous_geo_predicates(coverage_db):
    area, _ = await area_with_streets([1])
    query = _build_backfill_trip_query(area, trip_mode="both")
    assert query["source"] == "bouncie"
    for branch in query["$or"]:
        geometry = branch.get("gps") or branch.get("matchedGps")
        assert "$geoIntersects" in geometry and "$ne" not in geometry


@pytest.mark.asyncio
async def test_create_area_enqueues_ingestion_job(coverage_db) -> None:
    class _QueuedJob:
        def __init__(self, job_id: str) -> None:
            self.job_id = job_id

    class _Pool:
        def __init__(self) -> None:
            self.enqueue_job = AsyncMock(return_value=_QueuedJob("arq-ingestion-1"))

    pool = _Pool()
    boundary = {
        "type": "Polygon",
        "coordinates": [
            [
                [-97.2, 31.5],
                [-97.2, 31.6],
                [-97.1, 31.6],
                [-97.1, 31.5],
                [-97.2, 31.5],
            ],
        ],
    }

    with patch(
        "street_coverage.ingestion.get_arq_pool", new=AsyncMock(return_value=pool)
    ):
        area = await coverage_ingestion.create_area(
            display_name="Queued Ingestion Area",
            area_type="city",
            boundary=boundary,
            trip_mode="matched",
        )

    assert area.id is not None
    job = await Job.find_one({"area_id": area.id, "job_type": "area_ingestion"})
    assert job is not None
    assert job.operation_id == "arq-ingestion-1"
    assert job.task_id == "arq-ingestion-1"
    pool.enqueue_job.assert_awaited_once_with(
        "run_area_ingestion_job",
        str(area.id),
        str(job.id),
        "matched",
    )


@pytest.mark.asyncio
async def test_rebuild_area_enqueues_ingestion_job(coverage_db) -> None:
    class _QueuedJob:
        def __init__(self, job_id: str) -> None:
            self.job_id = job_id

    class _Pool:
        def __init__(self) -> None:
            self.enqueue_job = AsyncMock(return_value=_QueuedJob("arq-rebuild-1"))

    pool = _Pool()
    area = CoverageArea(
        display_name="Rebuild Queue Area",
        status="ready",
        health="healthy",
        last_backfill_trip_endtime=datetime(2025, 1, 3, tzinfo=UTC),
        boundary={
            "type": "Polygon",
            "coordinates": [
                [
                    [-97.2, 31.5],
                    [-97.2, 31.6],
                    [-97.1, 31.6],
                    [-97.1, 31.5],
                    [-97.2, 31.5],
                ],
            ],
        },
    )
    await area.insert()
    assert area.id is not None

    with patch(
        "street_coverage.ingestion.get_arq_pool", new=AsyncMock(return_value=pool)
    ):
        created_job = await coverage_ingestion.rebuild_area(
            area.id, trip_mode="regular"
        )

    assert created_job.id is not None
    refreshed_job = await Job.get(created_job.id)
    assert refreshed_job is not None
    assert refreshed_job.operation_id == "arq-rebuild-1"
    assert refreshed_job.task_id == "arq-rebuild-1"

    rebuilt_area = await CoverageArea.get(area.id)
    assert rebuilt_area is not None
    assert rebuilt_area.last_backfill_trip_endtime.replace(tzinfo=UTC) == datetime(
        2025, 1, 3, tzinfo=UTC
    )
    assert rebuilt_area.pending_area_version == rebuilt_area.area_version + 1

    pool.enqueue_job.assert_awaited_once_with(
        "run_area_ingestion_job",
        str(area.id),
        str(created_job.id),
        "regular",
    )


@pytest.mark.asyncio
async def test_backfill_area_enqueues_backfill_job(coverage_db) -> None:
    class _QueuedJob:
        def __init__(self, job_id: str) -> None:
            self.job_id = job_id

    class _Pool:
        def __init__(self) -> None:
            self.enqueue_job = AsyncMock(return_value=_QueuedJob("arq-backfill-1"))

    pool = _Pool()
    area = CoverageArea(
        display_name="Backfill Queue Area",
        status="ready",
        health="healthy",
    )
    await area.insert()
    assert area.id is not None

    with patch(
        "street_coverage.ingestion.get_arq_pool", new=AsyncMock(return_value=pool)
    ):
        created_job = await coverage_ingestion.backfill_area(area.id, trip_mode="both")

    assert created_job.id is not None
    refreshed_job = await Job.get(created_job.id)
    assert refreshed_job is not None
    assert refreshed_job.operation_id == "arq-backfill-1"
    assert refreshed_job.task_id == "arq-backfill-1"
    pool.enqueue_job.assert_awaited_once_with(
        "run_area_backfill_job",
        str(area.id),
        str(created_job.id),
        "both",
    )


@pytest.mark.asyncio
async def test_ingestion_pipeline_respects_cancelled_job(
    coverage_db,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    area = CoverageArea(
        display_name="Cancelled Ingestion Area",
        status="initializing",
        health="unavailable",
    )
    await area.insert()
    assert area.id is not None

    job = Job(
        job_type="area_ingestion",
        area_id=area.id,
        status="cancelled",
        stage="Cancelled by user",
        message="Cancelled",
    )
    await job.insert()
    assert job.id is not None

    # Ensure the pipeline exits early and doesn't overwrite the cancelled status.
    await coverage_ingestion._run_ingestion_pipeline(area.id, job.id)

    job_after = await Job.get(job.id)
    assert job_after is not None
    assert job_after.status == "cancelled"
    assert job_after.stage == "Cancelled by user"
    assert job_after.completed_at is not None

    area_after = await CoverageArea.get(area.id)
    assert area_after is not None
    assert area_after.status == "error"
    assert area_after.last_error == "Cancelled by user"


async def test_latest_drive_ignores_unmatched_trips_and_retracts_corrections(
    coverage_db,
):
    area, ids = await area_with_streets([1])
    road = (await Street.find_one({"segment_id": ids[0]})).geometry
    day = datetime(2025, 1, 1, tzinfo=UTC)
    first = await _trace_trip(road, day)
    second = await _trace_trip(road, datetime(2025, 1, 2, tzinfo=UTC))
    away = {"type": "LineString", "coordinates": [[-106.95, 39], [-106.95, 39.001]]}
    await _trace_trip(away, datetime(2025, 1, 3, tzinfo=UTC))
    await backfill_coverage_for_area(area.id, trip_mode="regular")
    current = await CoverageArea.get(area.id)
    assert current.last_coverage_trip_at == second.endTime
    second.gps = away
    await second.save()
    await update_coverage_for_trip(second.model_dump(), second.id, "regular")
    assert (await CoverageArea.get(area.id)).last_coverage_trip_at == first.endTime


async def test_trace_just_outside_area_can_match_border_road(coverage_db):
    area, ids = await area_with_streets([1])
    await area.set({"bounding_box": [-107, 39, -106.99, 39.01]})
    raw = {
        "type": "LineString",
        "coordinates": [[-107.00005, 39], [-107.00005, 39.001]],
    }
    trip = await _trace_trip(raw, datetime(2025, 1, 1, tzinfo=UTC))
    await update_coverage_for_trip(trip.model_dump(), trip.id, "regular")
    event = await CoverageDriveEvent.find_one({"trip_id": trip.id})
    assert event.segment_ids == ids
    polygon = _build_backfill_trip_query(area)["$or"][0]["gps"]["$geoIntersects"][
        "$geometry"
    ]
    assert polygon["coordinates"][0][0][0] < -107.00005


async def test_backfill_counts_partial_changes_and_retractions_once(coverage_db):
    area, ids = await area_with_streets([1])
    half = {"type": "LineString", "coordinates": [[-107, 39], [-107, 39.0005]]}
    trip = await _trace_trip(half, datetime(2025, 1, 1, tzinfo=UTC))
    progress = []

    async def report(state):
        progress.append(state)

    changed = await backfill_coverage_for_area(
        area.id, trip_mode="regular", progress_callback=report
    )
    assert changed == progress[-1]["segments_updated"] == 1
    assert "segments_updated" not in progress[0]
    assert (await CoverageArea.get(area.id)).driven_segments == 0
    assert await backfill_coverage_for_area(area.id, trip_mode="regular") == 0
    await trip.delete()
    assert await backfill_coverage_for_area(area.id, trip_mode="regular") == 1
    assert await CoverageState.find_one({"segment_id": ids[0]}) is None
