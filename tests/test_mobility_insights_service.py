from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from unittest.mock import AsyncMock

import h3
import pytest
from beanie import PydanticObjectId
from db_helpers import init_mock_beanie
from pymongo.errors import DuplicateKeyError

from analytics.services import mobility_insights_service as service
from analytics.services.mobility_insights_service import MobilityInsightsService
from db.models import H3StreetLabelCache, Trip, TripMobilityProfile


@pytest.fixture
async def mobility_db():
    return await init_mock_beanie(
        Trip,
        TripMobilityProfile,
        H3StreetLabelCache,
        database_name="test_mobility_db",
    )


async def _allow_corrupt_transaction_duplicates() -> None:
    """Drop the guard only in tests that exercise reconciliation of old corruption."""
    await TripMobilityProfile.get_pymongo_collection().drop_index(
        "trip_mobility_profiles_transaction_id_idx",
    )


async def _seed_trip_with_profile(
    *,
    transaction_id: str,
    imei: str,
    cell_counts: list[dict[str, object]],
    segment_counts: list[dict[str, object]] | None = None,
    source_geometry: str = "matchedGps",
) -> Trip:
    now = datetime.now(UTC)
    ordered_cell_ids: list[str] = []
    for cell in cell_counts:
        cell_id = str(cell.get("h3") or "").strip()
        if cell_id:
            ordered_cell_ids.append(cell_id)
    for segment in segment_counts or []:
        for field in ("h3_a", "h3_b"):
            cell_id = str(segment.get(field) or "").strip()
            if cell_id and cell_id not in ordered_cell_ids:
                ordered_cell_ids.append(cell_id)

    sampled_coords: list[list[float]] = []
    for cell_id in ordered_cell_ids[:6]:
        try:
            lat, lon = h3.cell_to_latlng(cell_id)
        except Exception:
            continue
        sampled_coords.append([float(lon), float(lat)])
    if len(sampled_coords) == 1:
        sampled_coords.append(
            [
                sampled_coords[0][0] + 0.0012,
                sampled_coords[0][1] + 0.0012,
            ],
        )
    if len(sampled_coords) < 2:
        sampled_coords = [
            [-122.4312, 37.7731],
            [-122.4250, 37.7765],
        ]
    geometry = {
        "type": "LineString",
        "coordinates": sampled_coords,
    }
    trip = Trip(
        transactionId=transaction_id,
        imei=imei,
        source="bouncie",
        startTime=now - timedelta(minutes=30),
        endTime=now - timedelta(minutes=10),
        gps=geometry,
        matchedGps=geometry if source_geometry == "matchedGps" else None,
        mobility_synced_at=now,
    )
    await trip.insert()

    profile = TripMobilityProfile(
        trip_id=trip.id,
        transaction_id=transaction_id,
        imei=imei,
        start_time=trip.startTime,
        end_time=trip.endTime,
        h3_resolution=11,
        sample_spacing_m=30.0,
        source_geometry=source_geometry,
        total_distance_miles=3.2,
        cell_counts=cell_counts,
        segment_counts=segment_counts or [],
        updated_at=now,
    )
    await profile.insert()
    return trip


@pytest.mark.asyncio
async def test_sync_trip_creates_profile_and_marks_trip_synced(mobility_db) -> None:
    now = datetime.now(UTC)
    trip = Trip(
        transactionId="trip-sync-1",
        imei="imei-a",
        source="bouncie",
        startTime=now - timedelta(minutes=20),
        endTime=now - timedelta(minutes=5),
        gps={
            "type": "LineString",
            "coordinates": [
                [-122.4312, 37.7731],
                [-122.4250, 37.7765],
                [-122.4185, 37.7801],
            ],
        },
        matchedGps={
            "type": "LineString",
            "coordinates": [
                [-122.4312, 37.7731],
                [-122.4250, 37.7765],
                [-122.4185, 37.7801],
            ],
        },
    )
    await trip.insert()

    synced = await MobilityInsightsService.sync_trip(trip)
    assert synced is True

    profile = await TripMobilityProfile.find_one({"trip_id": trip.id})
    assert profile is not None
    assert profile.transaction_id == "trip-sync-1"
    assert profile.cell_counts
    assert profile.segment_counts
    assert profile.source_geometry == "matchedGps"

    refreshed = await Trip.get(trip.id)
    assert refreshed is not None
    assert refreshed.mobility_synced_at is not None


@pytest.mark.asyncio
async def test_street_label_lookup_refreshes_geocoder_per_call_when_uncached(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del mobility_db

    class _Geocoder:
        def __init__(self, label: str) -> None:
            self.label = label

        async def reverse(self, _lat: float, _lon: float) -> dict[str, Any]:
            return {
                "display_name": f"{self.label} Avenue, Test City, TX",
                "address": {"road": f"{self.label} Avenue"},
            }

    geocoder_resolver = AsyncMock(
        side_effect=[_Geocoder("Alpha"), _Geocoder("Beta")],
    )
    monkeypatch.setattr(
        "analytics.services.mobility_insights_service.get_geocoder",
        geocoder_resolver,
    )

    cell_a = str(h3.latlng_to_cell(37.7749, -122.4194, 11))
    cell_b = str(h3.latlng_to_cell(37.7810, -122.4110, 11))

    resolve = MobilityInsightsService._resolve_street_names_for_cells
    assert await resolve([cell_a], resolution=11) == {cell_a: "Alpha Avenue"}
    assert await resolve([cell_b], resolution=11) == {cell_b: "Beta Avenue"}
    assert geocoder_resolver.await_count == 2


@pytest.mark.asyncio
async def test_remembered_street_labels_skip_the_geocoder(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del mobility_db
    named, nameless, failing = (
        str(h3.latlng_to_cell(37.77 + step / 100, -122.41, 11)) for step in range(3)
    )
    await H3StreetLabelCache(
        h3_cell=named, resolution=11, street_name="Oak Street"
    ).insert()
    await H3StreetLabelCache(h3_cell=nameless, resolution=11).insert()
    geocoder = AsyncMock()
    geocoder.reverse.side_effect = RuntimeError("geocoder down")
    monkeypatch.setattr(
        "analytics.services.mobility_insights_service.get_geocoder",
        AsyncMock(return_value=geocoder),
    )

    names = await MobilityInsightsService._resolve_street_names_for_cells(
        [named, nameless, failing, named],
        resolution=11,
    )

    assert names == {named: "Oak Street", nameless: None, failing: None}
    assert geocoder.reverse.await_count == 1
    # A lookup that failed is tried again next time, not saved as "no street".
    assert await H3StreetLabelCache.find_one({"h3_cell": failing}) is None


def test_entity_paths_join_steps_and_cap_repeat_passes() -> None:
    line = [[-122.4462, 37.7685], [-122.4174, 37.7685]]
    cells = [
        h3.latlng_to_cell(lat, lon, service.H3_RESOLUTION)
        for lon, lat in service._sample_line_points(line, service.H3_SAMPLE_SPACING_M)
    ]
    crossing = next(service._segment_key(a, b)[0] for a, b in pairwise(cells) if a != b)

    streets, segments = MobilityInsightsService._trace_entity_paths(
        [{"type": "LineString", "coordinates": line}] * 40,
        street_key_by_cell=dict.fromkeys(cells, "long street"),
        segment_keys={crossing},
    )

    assert len(streets["long street"]) == 40
    assert len(streets["long street"][0]) == len(cells)
    assert streets["long street"][0][0] == line[0]
    assert streets["long street"][0][-1] == line[-1]
    assert len(segments[crossing]) == service.MAX_PATHS_PER_SEGMENT


@pytest.mark.asyncio
async def test_get_mobility_insights_aggregates_segments_and_streets(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MobilityInsightsService,
        "_look_up_street_name",
        AsyncMock(return_value="Market Street"),
    )
    monkeypatch.setattr(
        "analytics.services.mobility_insights_service.get_geocoder",
        AsyncMock(),
    )

    now = datetime.now(UTC)
    trip = Trip(
        transactionId="trip-sync-2",
        imei="imei-b",
        source="bouncie",
        startTime=now - timedelta(hours=1),
        endTime=now - timedelta(minutes=30),
        gps={
            "type": "LineString",
            "coordinates": [
                [-122.4462, 37.7685],
                [-122.4365, 37.7728],
                [-122.4270, 37.7772],
                [-122.4174, 37.7816],
            ],
        },
        matchedGps={
            "type": "LineString",
            "coordinates": [
                [-122.4462, 37.7685],
                [-122.4365, 37.7728],
                [-122.4270, 37.7772],
                [-122.4174, 37.7816],
            ],
        },
    )
    await trip.insert()
    await MobilityInsightsService.sync_trip(trip)

    profile = await TripMobilityProfile.find_one({"trip_id": trip.id})
    assert profile is not None
    assert profile.cell_counts

    # Seed the street-name cache so top-street grouping can be asserted
    first_cell = profile.cell_counts[0].h3
    await H3StreetLabelCache(
        h3_cell=first_cell,
        resolution=profile.h3_resolution,
        street_name="Market Street",
        normalized_street_name="market street",
    ).insert()

    insights = await MobilityInsightsService.get_mobility_insights({})

    assert insights["trip_count"] == 1
    assert insights["profiled_trip_count"] == 1
    assert insights["analysis_scope"]["geometry_source"] == "matchedGps"
    assert insights["top_segments"]
    assert "label" in insights["top_segments"][0]
    assert "|" not in insights["top_segments"][0]["label"]
    assert insights["map_center"] is not None
    assert any(
        row.get("street_name") == "Market Street"
        for row in insights.get("top_streets", [])
    )
    assert "metric_basis" in insights
    assert insights["metric_basis"]["top_streets_primary"] == "distinct_trips"
    assert insights["metric_basis"]["top_segments_primary"] == "distinct_trips"
    assert (
        insights["top_streets"][0]["times_driven"]
        == insights["top_streets"][0]["trip_count"]
    )
    assert insights["top_streets"][0]["paths"]
    assert insights["top_segments"][0]["paths"]
    assert insights["validation"]["consistency"]["ranked_street_count"] >= len(
        insights["top_streets"],
    )
    for row in [*insights["top_streets"], *insights["top_segments"]]:
        for path in row.get("paths", []):
            assert len(path) >= 2
            for lon, lat in path:
                assert -180 <= float(lon) <= 180
                assert -90 <= float(lat) <= 90


@pytest.mark.asyncio
async def test_top_street_counts_one_trip_across_many_geometry_samples(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MobilityInsightsService,
        "sync_unsynced_trips_for_query",
        AsyncMock(return_value=(0, 0)),
    )

    c1 = h3.latlng_to_cell(37.7749, -122.4194, 11)
    c2 = h3.latlng_to_cell(37.7810, -122.4194, 11)
    c3 = h3.latlng_to_cell(37.7870, -122.4194, 11)

    await _seed_trip_with_profile(
        transaction_id="trip-long-street-1",
        imei="imei-long-1",
        cell_counts=[
            {"h3": c1, "traversals": 38, "distance_miles": 0.8},
            {"h3": c2, "traversals": 34, "distance_miles": 0.9},
            {"h3": c3, "traversals": 29, "distance_miles": 0.7},
        ],
        segment_counts=[
            {
                "segment_key": f"{c1}|{c2}",
                "h3_a": c1,
                "h3_b": c2,
                "traversals": 30,
                "distance_miles": 0.9,
            },
        ],
    )

    for cell in (c1, c2, c3):
        await H3StreetLabelCache(
            h3_cell=cell,
            resolution=11,
            street_name="Long Street",
            normalized_street_name="long street",
        ).insert()

    insights = await MobilityInsightsService.get_mobility_insights({})
    assert insights["top_streets"]
    top = insights["top_streets"][0]
    assert top["street_name"] == "Long Street"
    assert top["trip_count"] == 1
    assert top["traversals"] == 101
    assert top["times_driven"] == 1
    assert top["paths"]


@pytest.mark.asyncio
async def test_top_street_sort_prioritizes_distinct_trips_over_sample_count(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MobilityInsightsService,
        "sync_unsynced_trips_for_query",
        AsyncMock(return_value=(0, 0)),
    )

    alpha_cell = h3.latlng_to_cell(37.7600, -122.4300, 11)
    beta_cell = h3.latlng_to_cell(37.7900, -122.4100, 11)

    await _seed_trip_with_profile(
        transaction_id="trip-alpha-1",
        imei="imei-alpha-1",
        cell_counts=[{"h3": alpha_cell, "traversals": 11, "distance_miles": 0.6}],
    )
    await _seed_trip_with_profile(
        transaction_id="trip-alpha-2",
        imei="imei-alpha-2",
        cell_counts=[{"h3": alpha_cell, "traversals": 9, "distance_miles": 0.4}],
    )
    await _seed_trip_with_profile(
        transaction_id="trip-beta-1",
        imei="imei-beta-1",
        cell_counts=[{"h3": beta_cell, "traversals": 120, "distance_miles": 1.5}],
    )

    await H3StreetLabelCache(
        h3_cell=alpha_cell,
        resolution=11,
        street_name="Alpha Avenue",
        normalized_street_name="alpha avenue",
    ).insert()
    await H3StreetLabelCache(
        h3_cell=beta_cell,
        resolution=11,
        street_name="Beta Boulevard",
        normalized_street_name="beta boulevard",
    ).insert()

    insights = await MobilityInsightsService.get_mobility_insights({})
    streets = insights["top_streets"]
    assert streets[0]["street_name"] == "Alpha Avenue"
    assert streets[1]["street_name"] == "Beta Boulevard"
    assert streets[0]["trip_count"] == 2
    assert streets[1]["trip_count"] == 1
    assert streets[0]["traversals"] < streets[1]["traversals"]


@pytest.mark.asyncio
async def test_top_segments_include_trip_count_and_traversal_contract(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MobilityInsightsService,
        "sync_unsynced_trips_for_query",
        AsyncMock(return_value=(0, 0)),
    )

    seg_a = h3.latlng_to_cell(37.7680, -122.4450, 11)
    seg_b = next(cell for cell in h3.grid_disk(seg_a, 1) if str(cell) != str(seg_a))

    lat_a, lon_a = h3.cell_to_latlng(seg_a)
    lat_b, lon_b = h3.cell_to_latlng(seg_b)

    now = datetime.now(UTC)
    for idx in range(2):
        trip = Trip(
            transactionId=f"trip-segment-{idx + 1}",
            imei=f"imei-seg-{idx + 1}",
            source="bouncie",
            startTime=now - timedelta(hours=idx + 1),
            endTime=now - timedelta(hours=idx + 1) + timedelta(minutes=20),
            gps={
                "type": "LineString",
                "coordinates": [
                    [lon_a, lat_a],
                    [lon_b, lat_b],
                ],
            },
            matchedGps={
                "type": "LineString",
                "coordinates": [
                    [lon_a, lat_a],
                    [lon_b, lat_b],
                ],
            },
        )
        await trip.insert()
        await MobilityInsightsService.sync_trip(trip)

    await H3StreetLabelCache(
        h3_cell=seg_a,
        resolution=11,
        street_name="Segment Street",
        normalized_street_name="segment street",
    ).insert()
    await H3StreetLabelCache(
        h3_cell=seg_b,
        resolution=11,
        street_name="Segment Street",
        normalized_street_name="segment street",
    ).insert()

    insights = await MobilityInsightsService.get_mobility_insights({})
    assert insights["top_segments"]
    top_segment = insights["top_segments"][0]
    assert "trip_count" in top_segment
    assert "traversals" in top_segment
    assert "times_driven" in top_segment
    assert "paths" in top_segment
    assert top_segment["trip_count"] == 2
    assert top_segment["traversals"] >= 2
    assert top_segment["times_driven"] == top_segment["trip_count"]


@pytest.mark.asyncio
async def test_mobility_insights_excludes_profiles_without_matched_geometry(
    mobility_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MobilityInsightsService,
        "sync_unsynced_trips_for_query",
        AsyncMock(return_value=(0, 0)),
    )

    c1 = h3.latlng_to_cell(37.7730, -122.4310, 11)
    c2 = h3.latlng_to_cell(37.7760, -122.4250, 11)
    seg_key = "|".join(sorted([c1, c2]))

    await _seed_trip_with_profile(
        transaction_id="trip-matched",
        imei="imei-matched",
        cell_counts=[{"h3": c1, "traversals": 8, "distance_miles": 0.6}],
        segment_counts=[
            {
                "segment_key": seg_key,
                "h3_a": min(c1, c2),
                "h3_b": max(c1, c2),
                "traversals": 11,
                "distance_miles": 0.7,
            },
        ],
        source_geometry="matchedGps",
    )
    await _seed_trip_with_profile(
        transaction_id="trip-gps-only",
        imei="imei-gps",
        cell_counts=[{"h3": c1, "traversals": 50, "distance_miles": 4.2}],
        source_geometry="gps",
    )

    await H3StreetLabelCache(
        h3_cell=c1,
        resolution=11,
        street_name="Matched Street",
        normalized_street_name="matched street",
    ).insert()
    await H3StreetLabelCache(
        h3_cell=c2,
        resolution=11,
        street_name="Matched Street",
        normalized_street_name="matched street",
    ).insert()

    insights = await MobilityInsightsService.get_mobility_insights({})
    assert insights["trip_count"] == 1
    assert insights["profiled_trip_count"] == 1
    assert insights["top_streets"]
    assert insights["top_streets"][0]["street_name"] == "Matched Street"


_PROFILE_GEOMETRY = {
    "type": "LineString",
    "coordinates": [
        [-122.4312, 37.7731],
        [-122.4250, 37.7765],
        [-122.4185, 37.7801],
    ],
}


async def _insert_bouncie_trip(
    transaction_id: str, imei: str = "imei-reimport"
) -> Trip:
    now = datetime.now(UTC)
    trip = Trip(
        transactionId=transaction_id,
        imei=imei,
        source="bouncie",
        startTime=now - timedelta(minutes=20),
        endTime=now - timedelta(minutes=5),
        gps=_PROFILE_GEOMETRY,
        matchedGps=_PROFILE_GEOMETRY,
    )
    await trip.insert()
    return trip


@pytest.mark.asyncio
async def test_sync_trip_reuses_profile_when_transaction_reimported(
    mobility_db,
) -> None:
    """A re-imported transaction must not strand a second profile."""
    del mobility_db
    transaction_id = "trip-reimport-1"

    original = await _insert_bouncie_trip(transaction_id)
    assert await MobilityInsightsService.sync_trip(original) is True
    original_id = original.id

    # Simulate delete + re-import: same Bouncie transaction, new ObjectId.
    await original.delete()
    reimported = await _insert_bouncie_trip(transaction_id)
    assert reimported.id != original_id
    assert await MobilityInsightsService.sync_trip(reimported) is True

    profiles = await TripMobilityProfile.find(
        {"transaction_id": transaction_id},
    ).to_list()
    assert len(profiles) == 1
    assert profiles[0].trip_id == reimported.id


@pytest.mark.asyncio
async def test_remove_trip_clears_profile_from_previous_object_id(mobility_db) -> None:
    del mobility_db
    transaction_id = "trip-reimport-2"
    stale_trip_id = PydanticObjectId()

    trip = await _insert_bouncie_trip(transaction_id)
    await MobilityInsightsService.sync_trip(trip)
    await _allow_corrupt_transaction_duplicates()
    # A profile left behind by an earlier ObjectId for the same transaction.
    await TripMobilityProfile(
        trip_id=stale_trip_id,
        transaction_id=transaction_id,
        imei=trip.imei,
    ).insert()

    await MobilityInsightsService.remove_trip(trip.id)

    assert await TripMobilityProfile.find({}).count() == 0


@pytest.mark.asyncio
async def test_dedupe_profiles_keeps_the_live_trip_profile(mobility_db) -> None:
    del mobility_db
    await _allow_corrupt_transaction_duplicates()
    transaction_id = "trip-dupe-1"
    now = datetime.now(UTC)

    trip = await _insert_bouncie_trip(transaction_id)
    orphan_id = PydanticObjectId()
    # Orphan is newer, so only liveness should decide the survivor.
    await TripMobilityProfile(
        trip_id=orphan_id,
        transaction_id=transaction_id,
        imei=trip.imei,
        updated_at=now + timedelta(hours=1),
    ).insert()
    await TripMobilityProfile(
        trip_id=trip.id,
        transaction_id=transaction_id,
        imei=trip.imei,
        updated_at=now,
    ).insert()

    result = await MobilityInsightsService.dedupe_profiles_by_transaction()

    assert result["transactions_scanned"] == 1
    assert result["profiles_removed"] == 1
    assert result["orphans_removed"] == 0
    remaining = await TripMobilityProfile.find({}).to_list()
    assert len(remaining) == 1
    assert remaining[0].trip_id == trip.id


@pytest.mark.asyncio
async def test_dedupe_profiles_dry_run_removes_nothing(mobility_db) -> None:
    del mobility_db
    await _allow_corrupt_transaction_duplicates()
    transaction_id = "trip-dupe-2"
    trip = await _insert_bouncie_trip(transaction_id)
    await TripMobilityProfile(
        trip_id=trip.id,
        transaction_id=transaction_id,
    ).insert()
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id=transaction_id,
    ).insert()

    result = await MobilityInsightsService.dedupe_profiles_by_transaction(dry_run=True)

    assert result["transactions_scanned"] == 1
    assert result["profiles_removed"] == 1
    assert await TripMobilityProfile.find({}).count() == 2


@pytest.mark.asyncio
async def test_sync_trip_collapses_pre_existing_duplicate_profiles(mobility_db) -> None:
    """Syncing must not collide with a sibling holding the same trip_id."""
    del mobility_db
    await _allow_corrupt_transaction_duplicates()
    transaction_id = "trip-dupe-3"
    trip = await _insert_bouncie_trip(transaction_id)

    # The production shape: one profile on a stale ObjectId, one on the
    # current trip, both under the same Bouncie transaction.
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id=transaction_id,
        imei=trip.imei,
    ).insert()
    await TripMobilityProfile(
        trip_id=trip.id,
        transaction_id=transaction_id,
        imei=trip.imei,
    ).insert()

    assert await MobilityInsightsService.sync_trip(trip) is True

    remaining = await TripMobilityProfile.find({}).to_list()
    assert len(remaining) == 1
    assert remaining[0].trip_id == trip.id
    assert remaining[0].transaction_id == transaction_id


@pytest.mark.asyncio
async def test_transaction_identity_rejects_a_second_mobility_profile(
    mobility_db,
) -> None:
    del mobility_db
    transaction_id = "trip-unique-1"
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id=transaction_id,
    ).insert()

    with pytest.raises(DuplicateKeyError):
        await TripMobilityProfile(
            trip_id=PydanticObjectId(),
            transaction_id=transaction_id,
        ).insert()


def test_transaction_identity_guard_only_indexes_string_values() -> None:
    index = next(
        candidate
        for candidate in TripMobilityProfile.Settings.indexes
        if candidate.document.get("name") == "trip_mobility_profiles_transaction_id_idx"
    )

    assert index.document.get("unique") is True
    assert index.document.get("partialFilterExpression") == {
        "transaction_id": {"$type": "string"},
    }


@pytest.mark.asyncio
async def test_dedupe_relinks_lone_survivor_pointing_at_stale_trip(mobility_db) -> None:
    """A single profile on a stale ObjectId must be relinked, not left broken."""
    del mobility_db
    transaction_id = "trip-relink-1"
    trip = await _insert_bouncie_trip(transaction_id)
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id=transaction_id,
        imei=trip.imei,
    ).insert()

    result = await MobilityInsightsService.dedupe_profiles_by_transaction()

    assert result["profiles_removed"] == 0
    assert result["profiles_relinked"] == 1
    remaining = await TripMobilityProfile.find({}).to_list()
    assert len(remaining) == 1
    assert remaining[0].trip_id == trip.id


@pytest.mark.asyncio
async def test_dedupe_removes_profiles_whose_trip_is_gone(mobility_db) -> None:
    del mobility_db
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id="trip-orphan-1",
        imei="imei-gone",
    ).insert()

    result = await MobilityInsightsService.dedupe_profiles_by_transaction()

    assert result["orphans_removed"] == 1
    assert result["profiles_removed"] == 0
    assert await TripMobilityProfile.find({}).count() == 0


@pytest.mark.asyncio
async def test_dedupe_leaves_a_correctly_linked_profile_untouched(mobility_db) -> None:
    del mobility_db
    transaction_id = "trip-clean-1"
    trip = await _insert_bouncie_trip(transaction_id)
    await MobilityInsightsService.sync_trip(trip)

    result = await MobilityInsightsService.dedupe_profiles_by_transaction()

    assert result["profiles_removed"] == 0
    assert result["orphans_removed"] == 0
    assert result["profiles_relinked"] == 0
    assert await TripMobilityProfile.find({}).count() == 1


@pytest.mark.asyncio
async def test_remove_trip_clears_stale_only_profile(mobility_db) -> None:
    """No profile points at the current trip; the stale one must still go."""
    del mobility_db
    transaction_id = "trip-stale-only"
    trip = await _insert_bouncie_trip(transaction_id)
    await TripMobilityProfile(
        trip_id=PydanticObjectId(),
        transaction_id=transaction_id,
        imei=trip.imei,
    ).insert()

    await MobilityInsightsService.remove_trip(trip.id, trip.transactionId)

    assert await TripMobilityProfile.find({}).count() == 0


@pytest.mark.asyncio
async def test_city_display_name_is_not_a_street(mobility_db):
    del mobility_db
    geocoder = AsyncMock()
    geocoder.reverse.return_value = {
        "display_name": "Town, State",
        "address": {"city": "Town"},
    }
    street = await MobilityInsightsService._look_up_street_name(
        str(h3.latlng_to_cell(37.7749, -122.4194, 11)),
        resolution=11,
        geocoder=geocoder,
    )
    assert street is None


@pytest.mark.asyncio
async def test_data_version_follows_trips_and_their_profiles(mobility_db) -> None:
    del mobility_db
    version = MobilityInsightsService.data_version
    trip = await _insert_bouncie_trip("version-1")
    await MobilityInsightsService.sync_trip(trip)
    first = await version({})
    assert await version({}) == first

    await MobilityInsightsService.sync_trip(trip)
    reprofiled = await version({})
    assert reprofiled != first

    trip.invalid = True
    await trip.save()
    assert await version({}) != reprofiled
