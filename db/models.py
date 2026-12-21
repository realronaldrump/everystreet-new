"""
Beanie ODM document models for MongoDB collections.

This module defines all document models using Beanie ODM, which provides:
- Automatic Pydantic validation
- Built-in async CRUD operations
- Proper ObjectId/datetime serialization
- Index definitions at the model level

Usage:
    from db.models import Trip, Vehicle

    # Find a trip
    trip = await Trip.find_one(Trip.transactionId == "abc123")

    # Insert a new document
    trip = Trip(transactionId="abc", ...)
    await trip.insert()

    # Update
    trip.status = "completed"
    await trip.save()
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any, ClassVar, Literal

from beanie import Document, Indexed, PydanticObjectId
from beanie.odm.fields import IndexModel
from pydantic import BaseModel, ConfigDict, Field, field_validator

from config import BOUNCIE_FETCH_CONCURRENCY_DEFAULT
from core.date_utils import parse_timestamp
from core.spatial import (
    GeometryService,
    sanitize_geojson_geometry,
    sanitize_geojson_point,
)
from map_data.models import GeoServiceHealth, MapServiceConfig
from street_coverage.matching import MATCHING_VERSION


class MapProvider(str, Enum):
    """Available mapping and routing providers."""

    SELF_HOSTED = "self_hosted"
    GOOGLE = "google"


class Trip(Document):
    """Trip document representing a driving trip record."""

    transactionId: Indexed(str, unique=True) | None = None

    vin: str | None = None
    imei: str | None = None
    status: str | None = None
    startTime: datetime | None = None
    startTimeZone: str | None = None
    startOdometer: float | None = None
    endTime: datetime | None = None
    endTimeZone: str | None = None
    endOdometer: float | None = None
    gps: dict[str, Any] | None = None
    displayGps: dict[str, Any] | None = None
    displayGpsStatus: str | None = None
    displayGpsSummary: dict[str, Any] | None = None
    displayGpsVersion: int | None = None
    displayGpsUpdatedAt: datetime | None = None
    displayMapPath: dict[str, Any] | None = None
    coordinates: list[dict[str, Any]] | None = None
    lastUpdate: datetime | None = None
    distance: float | None = None
    currentSpeed: float | None = None
    maxSpeed: float | None = None
    avgSpeed: float | None = None
    pointsRecorded: int | None = None
    sequence: int | None = None
    totalIdleDuration: float | None = None
    hardBrakingCounts: int | None = None
    hardAccelerationCounts: int | None = None
    fuelConsumed: float | None = None
    closed_reason: str | None = None
    source: str | None = "bouncie"
    saved_at: datetime | None = None
    processing_state: str | None = None
    processing_history: list[dict[str, Any]] | None = None
    coverage_emitted_at: datetime | None = None
    coverage_status: str = "not_requested"
    coverage_attempts: int = 0
    coverage_next_attempt_at: datetime | None = None
    coverage_lease_until: datetime | None = None
    coverage_lease_token: str | None = None
    coverage_error: str | None = None
    coverage_input_revision: str | None = None
    coverage_processed_revision: str | None = None
    mobility_synced_at: datetime | None = None
    inactive: bool = False
    inactive_at: datetime | None = None
    inactive_reason: str | None = None

    # Matched GPS data (consolidated from matched_trips)
    matchedGps: dict[str, Any] | None = None
    matchedMapPath: dict[str, Any] | None = None
    matchStatus: str | None = None
    matched_at: datetime | None = None
    matchProvider: str | None = None
    matchFallbackUsed: bool | None = None
    matchConfidence: float | None = None
    matchAttemptSummary: list[dict[str, Any]] | None = None

    # Place associations
    startGeoPoint: dict[str, Any] | None = None
    destinationGeoPoint: dict[str, Any] | None = None
    destinationPlaceId: str | None = None
    destinationPlaceName: str | None = None

    # Recurring route association (computed locally from stored trip data)
    recurringRouteId: PydanticObjectId | None = None
    recurringRouteBuildId: str | None = None
    recurringRoutePendingRouteId: PydanticObjectId | None = None
    recurringRoutePendingBuildId: str | None = None

    # Validation fields
    invalid: bool | None = None
    validated_at: datetime | None = None
    validation_status: str | None = None
    validation_message: str | None = None

    @field_validator(
        "startTime",
        "endTime",
        "lastUpdate",
        "displayGpsUpdatedAt",
        "matched_at",
        "validated_at",
        "mobility_synced_at",
        "inactive_at",
        mode="before",
    )
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        """Parse datetime fields using the centralized date_utils."""
        if v is None:
            return None
        return parse_timestamp(v)

    @field_validator("gps", "displayGps", "matchedGps", mode="before")
    @classmethod
    def validate_gps_data(cls, v: Any) -> dict[str, Any] | None:
        """Normalize GPS data to valid Point/LineString when possible."""
        if v is None:
            return None

        # Handle string input (parse JSON)
        if isinstance(v, str):
            try:
                import json

                v = json.loads(v)
            except json.JSONDecodeError:
                return None

        # Handle list input (convert to GeoJSON Point/LineString)
        if isinstance(v, list):
            if not v:
                return None
            return GeometryService.geometry_from_coordinate_pairs(
                v,
                allow_point=True,
                dedupe=True,
                validate=True,
            )

        # Handle dict input (GeoJSON) - sanitize if possible
        if isinstance(v, dict):
            return sanitize_geojson_geometry(v)

        return None

    @field_validator("startGeoPoint", "destinationGeoPoint", mode="before")
    @classmethod
    def validate_geo_point_fields(cls, v: Any) -> dict[str, Any] | None:
        """Normalize indexed GeoJSON point fields to valid WGS84 points."""
        if v is None:
            return None
        return sanitize_geojson_point(v)

    def validate_meaningful(self) -> tuple[bool, str | None]:
        """Validate that a trip represents actual driving."""
        dist = self.distance if self.distance is not None else 0.0
        max_speed = self.maxSpeed if self.maxSpeed is not None else 0.0

        duration_minutes = 0.0
        if self.startTime and self.endTime:
            diff = (self.endTime - self.startTime).total_seconds()
            duration_minutes = diff / 60.0

        same_location = False
        if self.gps and self.gps.get("type") == "LineString":
            coords = self.gps.get("coordinates")
            if coords and len(coords) >= 2:
                first = coords[0]
                last = coords[-1]
                if (
                    abs(first[0] - last[0]) < 0.0005
                    and abs(first[1] - last[1]) < 0.0005
                ):
                    same_location = True
        elif self.gps and self.gps.get("type") == "Point":
            same_location = True

        is_stationary = False
        if (
            dist <= 0.05
            and same_location
            and max_speed <= 0.5
            and duration_minutes < 10
        ):
            is_stationary = True
        if dist <= 0.01 and duration_minutes < 2:
            is_stationary = True

        if is_stationary:
            msg = f"Stationary trip (distance: {dist:.2f} mi, duration: {duration_minutes:.1f} min)"
            return False, msg

        return True, None

    class Settings:
        name = "trips"
        use_state_management = True
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [
                    ("coverage_status", 1),
                    ("coverage_next_attempt_at", 1),
                    ("coverage_lease_until", 1),
                ],
                name="trips_pending_coverage_idx",
            ),
            IndexModel([("startTime", 1)], name="trips_startTime_asc_idx"),
            IndexModel([("endTime", 1)], name="trips_endTime_asc_idx"),
            IndexModel([("endTime", -1)], name="trips_endTime_desc_idx"),
            IndexModel(
                [("source", 1), ("endTime", -1)],
                name="trips_source_endTime_desc_idx",
            ),
            IndexModel(
                [("source", 1), ("startTime", -1)],
                name="trips_source_startTime_desc_idx",
            ),
            IndexModel([("gps", "2dsphere")], name="trips_gps_2dsphere_idx"),
            IndexModel(
                [("displayGps", "2dsphere")],
                name="trips_displayGps_2dsphere_idx",
            ),
            IndexModel(
                [("startGeoPoint", "2dsphere")],
                name="trips_startGeoPoint_2dsphere_idx",
            ),
            IndexModel(
                [("destinationGeoPoint", "2dsphere")],
                name="trips_destinationGeoPoint_2dsphere_idx",
            ),
            IndexModel(
                [
                    ("startGeoPoint", "2dsphere"),
                    ("destinationGeoPoint", "2dsphere"),
                    ("_id", 1),
                ],
                name="trips_coverage_query_idx",
            ),
            IndexModel(
                [("destinationPlaceId", 1)],
                name="trips_destinationPlaceId_idx",
                sparse=True,
            ),
            IndexModel(
                [("destinationPlaceName", 1)],
                name="trips_destinationPlaceName_idx",
                sparse=True,
            ),
            IndexModel(
                [("recurringRouteId", 1), ("startTime", -1)],
                name="trips_recurringRoute_startTime_desc_idx",
                sparse=True,
            ),
            IndexModel(
                [("mobility_synced_at", 1)],
                name="trips_mobility_synced_at_idx",
                sparse=True,
            ),
            IndexModel(
                [("imei", 1), ("endTime", -1)],
                name="trips_imei_endTime_desc_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class TripMobilityCellStat(BaseModel):
    """Per-cell traversal statistics extracted from one trip."""

    h3: str
    traversals: int = 0
    distance_miles: float = 0.0

    model_config = ConfigDict(extra="allow")


class TripMobilitySegmentStat(BaseModel):
    """Per-segment traversal statistics extracted from one trip."""

    segment_key: str
    h3_a: str
    h3_b: str
    traversals: int = 0
    distance_miles: float = 0.0

    model_config = ConfigDict(extra="allow")


class TripMobilityProfile(Document):
    """
    Precomputed movement profile for a single trip.

    Stores H3 cell and H3-segment traversal counts so Insights can
    aggregate "most driven" views without recomputing geometry for every
    request.
    """

    trip_id: Indexed(PydanticObjectId, unique=True)
    transaction_id: str | None = None
    imei: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    h3_resolution: int = 11
    sample_spacing_m: float = 30.0
    source_geometry: str = "gps"  # matchedGps | gps
    total_distance_miles: float = 0.0
    cell_counts: list[TripMobilityCellStat] = Field(default_factory=list)
    segment_counts: list[TripMobilitySegmentStat] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("start_time", "end_time", "updated_at", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "trip_mobility_profiles"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("trip_id", 1)],
                name="trip_mobility_profiles_trip_id_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("transaction_id", 1)],
                name="trip_mobility_profiles_transaction_id_idx",
                unique=True,
                partialFilterExpression={"transaction_id": {"$type": "string"}},
            ),
            IndexModel(
                [("start_time", -1)],
                name="trip_mobility_profiles_start_time_desc_idx",
            ),
            IndexModel(
                [("imei", 1), ("start_time", -1)],
                name="trip_mobility_profiles_imei_start_time_desc_idx",
                sparse=True,
            ),
            IndexModel(
                [("updated_at", -1)],
                name="trip_mobility_profiles_updated_at_desc_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class H3StreetLabelCache(Document):
    """Cached reverse-geocoded street labels for H3 cells."""

    h3_cell: Indexed(str, unique=True)
    resolution: int
    street_name: str | None = None
    normalized_street_name: str | None = None
    display_name: str | None = None
    source: str = "nominatim"
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_used_at: datetime | None = None

    @field_validator("fetched_at", "last_used_at", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "h3_street_label_cache"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("h3_cell", 1)],
                name="h3_street_label_cache_h3_cell_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("last_used_at", -1)],
                name="h3_street_label_cache_last_used_desc_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class RecurringRoute(Document):
    """Locally-derived route template grouping multiple similar trips."""

    route_key: Indexed(str, unique=True)
    route_signature: str
    algorithm_version: int = 1
    params: dict[str, Any] = Field(default_factory=dict)

    # Display/edit fields
    name: str | None = None
    auto_name: str = ""
    start_label: str = ""
    end_label: str = ""
    start_place_id: str | None = None
    end_place_id: str | None = None

    # Geometry summary
    start_centroid: list[float] = Field(default_factory=list)  # [lon, lat]
    end_centroid: list[float] = Field(default_factory=list)  # [lon, lat]
    geometry: dict[str, Any] | None = None
    preview_svg_path: str | None = None

    # Aggregates
    trip_count: int = 0
    is_recurring: bool = False
    first_start_time: datetime | None = None
    last_start_time: datetime | None = None
    vehicle_imeis: list[str] = Field(default_factory=list)
    distance_miles_median: float | None = None
    distance_miles_avg: float | None = None
    duration_sec_median: float | None = None
    duration_sec_avg: float | None = None
    fuel_gal_avg: float | None = None
    cost_usd_avg: float | None = None
    max_speed_mph_max: float | None = None
    representative_trip_id: str | None = None

    # User customization
    color: str | None = None
    is_pinned: bool = False
    is_hidden: bool = False

    # Lifecycle
    is_active: bool = True
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    class Settings:
        name = "recurring_routes"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("is_pinned", -1), ("trip_count", -1), ("last_start_time", -1)],
                name="recurring_routes_pinned_count_last_idx",
            ),
            IndexModel(
                [("is_recurring", -1), ("trip_count", -1)],
                name="recurring_routes_recurring_count_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class TripIngestIssue(Document):
    """
    Persistent record of trip fetch/validation/processing issues.

    This is a user-facing diagnostics log shown in Settings -> Data. It
    is intentionally lightweight (counts + latest details) and time-
    bounded.
    """

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # "fetch_error" | "validation_failed" | "process_error" | ...
    issue_type: Indexed(str)
    source: str | None = None

    transactionId: str | None = None
    imei: str | None = None

    message: str | None = None
    details: dict[str, Any] | None = None

    occurrences: int = 1
    resolved: bool = False
    resolved_at: datetime | None = None

    # Deterministic identifier used for dedupe/upsert semantics.
    fingerprint: Indexed(str, unique=True) | None = None

    class Settings:
        name = "trip_ingest_issues"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("last_seen_at", 1)],
                name="trip_ingest_issues_ttl_idx",
                expireAfterSeconds=30 * 24 * 60 * 60,
            ),
            IndexModel(
                [("resolved", 1), ("issue_type", 1), ("last_seen_at", -1)],
                name="trip_ingest_issues_status_type_seen_idx",
            ),
            IndexModel(
                [("transactionId", 1)],
                name="trip_ingest_issues_tx_idx",
            ),
            IndexModel(
                [("imei", 1)],
                name="trip_ingest_issues_imei_idx",
            ),
            IndexModel(
                [("source", 1), ("last_seen_at", -1)],
                name="trip_ingest_issues_source_seen_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class OsmData(Document):
    """OSM data cache document."""

    location: dict[str, Any] | None = None
    type: str | None = None
    geojson: dict[str, Any] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    fetched_at: datetime | None = None

    class Settings:
        name = "osm_data"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("location", 1), ("type", 1)],
                name="osm_data_location_type_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class Place(Document):
    """Place/location document for visit tracking."""

    name: str | None = None
    geometry: dict[str, Any] | None = None  # GeoJSON geometry for custom places
    address: str | None = None
    category: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    visit_count: int = 0

    class Settings:
        name = "places"

    model_config = ConfigDict(extra="allow")


class PlacePreviewThemeImage(BaseModel):
    """Cached image bytes for one place preview theme."""

    content_type: str = "image/png"
    image_bytes: bytes
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    model_config = ConfigDict(extra="allow")


class PlacePreviewImage(Document):
    """Cached static map preview image for a custom place."""

    place_id: str
    geometry_hash: str
    bounds: list[float] = Field(default_factory=list)
    images: dict[str, PlacePreviewThemeImage] = Field(default_factory=dict)

    class Settings:
        name = "place_preview_images"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("place_id", 1)], name="place_preview_place_id_unique", unique=True
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageArea(Document):
    """
    A geographic area for street coverage tracking.

    Represents a coverage area with user-facing status and cached
    statistics.
    """

    display_name: Indexed(str, unique=True)
    area_type: str = "city"
    boundary: dict[str, Any] = Field(default_factory=dict)
    bounding_box: list[float] = Field(default_factory=list)
    status: str = "initializing"
    health: str = "unavailable"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_synced: datetime | None = None
    total_length_miles: float = 0.0
    driveable_length_miles: float = 0.0
    driven_length_miles: float = 0.0
    coverage_percentage: float = 0.0
    total_segments: int = 0
    driven_segments: int = 0
    undriveable_segments: int = 0
    undriveable_length_miles: float = 0.0
    area_version: int = 1
    osm_fetched_at: datetime | None = None
    road_filter_version: str | None = None
    road_filter_stats: dict[str, Any] = Field(default_factory=dict)
    osm_extract_id: str | None = None
    graph_extract_id: str | None = None
    graph_built_at: datetime | None = None
    graph_path: str | None = None
    coverage_backfill_extract_id: str | None = None
    coverage_backfilled_at: datetime | None = None
    last_error: str | None = None
    optimal_route_id: PydanticObjectId | None = None
    optimal_route_generated_at: datetime | None = None
    last_backfill_trip_endtime: datetime | None = None
    # Set when a refresh is requested while a coverage job is already
    # running, so the request is honoured once that job finishes instead
    # of being dropped.
    coverage_refresh_pending: bool = False
    journal_revision: int = 0
    journal_status: str = "pending"
    journal_built_at: datetime | None = None
    coverage_matching_version: str | None = None
    coverage_built_at: datetime | None = None
    last_coverage_trip_at: datetime | None = None
    coverage_rebuild_token: str | None = None
    pending_area_version: int | None = None
    coverage_rebuild_until: datetime | None = None
    remaining_length_miles: float = 0.0
    remaining_segments: int = 0
    is_complete: bool = False

    @field_validator("last_coverage_trip_at", mode="before")
    @classmethod
    def parse_last_coverage_trip(cls, value: Any) -> datetime | None:
        return parse_timestamp(value) if value is not None else None

    class Settings:
        name = "coverage_areas"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("status", 1)], name="coverage_areas_status_idx"),
            IndexModel(
                [("osm_fetched_at", 1)],
                name="coverage_areas_osm_fetched_idx",
            ),
            IndexModel(
                [("osm_extract_id", 1)],
                name="coverage_areas_osm_extract_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class GeneratedRoute(Document):
    """An immutable route result shared by preview, navigation and export."""

    task_id: Indexed(str, unique=True)
    area_id: Indexed(PydanticObjectId)
    area_version: int
    journal_revision: int
    kind: str
    segment_ids: list[str] = Field(default_factory=list)
    start_coords: list[float] | None = None
    result: dict[str, Any]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    class Settings:
        name = "generated_routes"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("created_at", -1)],
                name="generated_routes_area_created_idx",
            ),
        ]


class Street(Document):
    """
    Static street segment geometry derived from OSM.

    This is immutable for a given area version. Geometry and properties
    don't change unless the area is rebuilt with new OSM data.
    """

    segment_id: str
    area_id: Indexed(PydanticObjectId)
    area_version: int
    geometry: dict[str, Any] = Field(default_factory=dict)
    street_name: str | None = None
    highway_type: str = "unclassified"
    osm_id: int | None = None
    length_miles: float = 0.0
    road_key: str = ""
    street_key: str = ""
    osm_way_ids: list[int] = Field(default_factory=list)
    road_tags: dict[str, Any] = Field(default_factory=dict)
    graph_edge: dict[str, Any] | None = None
    osm_extract_id: str | None = None

    class Settings:
        name = "streets"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("segment_id", 1)],
                name="streets_area_segment_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("area_id", 1), ("geometry", "2dsphere")],
                name="streets_area_geo_idx",
            ),
            IndexModel(
                [("area_id", 1), ("area_version", 1)],
                name="streets_area_version_idx",
            ),
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("street_key", 1)],
                name="streets_area_name_idx",
            ),
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("osm_extract_id", 1)],
                name="streets_area_version_extract_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageState(Document):
    """
    Dynamic coverage status for a street segment.

    This is the mutable state that changes when trips are driven or when
    users manually mark segments. Geometry is NOT stored here.
    """

    area_id: Indexed(PydanticObjectId)
    segment_id: str
    status: str = "undriven"
    last_driven_at: datetime | None = None
    first_driven_at: datetime | None = None
    driven_by_trip_id: PydanticObjectId | None = None
    manually_marked: bool = False
    marked_at: datetime | None = None
    intervals: list[list[float]] = Field(default_factory=list)
    discovery_intervals: list[dict[str, Any]] = Field(default_factory=list)
    covered_length_miles: float = 0.0
    coverage_fraction: float = 0.0
    trip_count: int = 0
    evidence_source: str | None = None
    max_offset_meters: float | None = None

    @field_validator(
        "last_driven_at",
        "first_driven_at",
        "marked_at",
        mode="before",
    )
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        """Normalize CoverageState datetimes to explicit UTC-aware values."""
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_state"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("segment_id", 1)],
                name="coverage_state_area_segment_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("segment_id", 1)],
                name="coverage_state_segment_idx",
            ),
            IndexModel(
                [("area_id", 1), ("status", 1)],
                name="coverage_state_area_status_idx",
            ),
            IndexModel(
                [("status", 1)],
                name="coverage_state_status_idx",
            ),
            IndexModel(
                [("first_driven_at", 1)],
                name="coverage_state_first_driven_at_idx",
            ),
            IndexModel(
                [("area_id", 1), ("status", 1), ("segment_id", 1)],
                name="coverage_state_area_status_segment_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageDriveEvent(Document):
    """One historical trip's exact matches against a coverage-area version."""

    area_id: Indexed(PydanticObjectId)
    area_version: int
    trip_id: Indexed(PydanticObjectId)
    driven_at: datetime
    timezone: str | None = None
    geometry_source: str = "unknown"
    matching_mode: str = "both"
    matching_version: str = MATCHING_VERSION
    input_revision: str = ""
    segment_intervals: dict[str, list[list[float]]] = Field(default_factory=dict)
    segment_offsets: dict[str, float] = Field(default_factory=dict)
    segment_ids: list[str] = Field(default_factory=list)
    newly_driven_segment_ids: list[str] = Field(default_factory=list)
    journal_revision: int | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("driven_at", "created_at", "updated_at", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_drive_events"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("trip_id", 1)],
                name="coverage_drive_event_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("driven_at", 1)],
                name="coverage_drive_event_chronology_idx",
            ),
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("segment_ids", 1)],
                name="coverage_drive_event_segments_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageOverride(Document):
    """An owner decision tied to a road identity, independent of derived state."""

    area_id: PydanticObjectId
    road_key: str
    status: Literal["driven", "undriven", "undriveable"]
    geometry: dict[str, Any]
    street_name: str | None = None
    marked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("marked_at", mode="before")
    @classmethod
    def normalize_mark_time(cls, value):
        return parse_timestamp(value)

    class Settings:
        name = "coverage_overrides"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("area_id", 1), ("road_key", 1)], unique=True),
        ]


class CoverageJournalEntry(Document):
    """A bounded row in a revisioned journal projection."""

    area_id: PydanticObjectId
    area_version: int
    revision: int
    kind: str
    key: str
    order: int = 0
    occurred_at: datetime | None = None
    data: dict[str, Any]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("occurred_at", "created_at", mode="before")
    @classmethod
    def normalize_entry_time(cls, value):
        return parse_timestamp(value) if value else None

    class Settings:
        name = "coverage_journal_entries"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [
                    ("area_id", 1),
                    ("area_version", 1),
                    ("revision", 1),
                    ("kind", 1),
                    ("key", 1),
                ],
                unique=True,
            ),
            IndexModel(
                [("area_id", 1), ("revision", 1), ("kind", 1), ("occurred_at", -1)]
            ),
        ]


class CoverageGoal(Document):
    """A persisted completion target for one coverage area."""

    area_id: Indexed(PydanticObjectId)
    target_percentage: float = 100.0
    target_date: datetime | None = None
    preferred_mission_minutes: int = 90
    baseline_percentage: float = 0.0
    baseline_driven_miles: float = 0.0
    status: str = "active"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None

    @field_validator(
        "target_date",
        "created_at",
        "updated_at",
        "completed_at",
        mode="before",
    )
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_goals"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1)],
                name="coverage_goal_area_unique_idx",
                unique=True,
            ),
            IndexModel(
                [("status", 1), ("target_date", 1)],
                name="coverage_goal_status_target_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageMission(Document):
    """A bounded drive plan for advancing one coverage goal."""

    area_id: Indexed(PydanticObjectId)
    goal_id: PydanticObjectId | None = None
    area_version: int
    journal_revision: int
    status: str = "ready"
    target_segment_ids: list[str] = Field(default_factory=list)
    baseline_intervals: dict[str, list[list[float]]] = Field(default_factory=dict)
    mapped_segment_ids: list[str] = Field(default_factory=list)
    completed_segment_ids: list[str] = Field(default_factory=list)
    start_location: dict[str, float] | None = None
    requested_minutes: int = 90
    target_miles: float = 0.0
    route_distance_miles: float | None = None
    estimated_duration_minutes: float | None = None
    estimate_basis: str | None = None
    predicted_coverage_gain: float = 0.0
    predicted_coverage_after: float = 0.0
    confidence: str = "low"
    route_job_id: str | None = None
    route_id: PydanticObjectId | None = None
    actual_trip_ids: list[PydanticObjectId] = Field(default_factory=list)
    actual_new_miles: float = 0.0
    actual_coverage_gain: float = 0.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @field_validator(
        "created_at",
        "updated_at",
        "started_at",
        "completed_at",
        mode="before",
    )
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_missions"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("status", 1), ("created_at", -1)],
                name="coverage_mission_area_status_idx",
            ),
            IndexModel(
                [("goal_id", 1), ("created_at", -1)],
                name="coverage_mission_goal_idx",
            ),
            IndexModel(
                [("route_job_id", 1)],
                name="coverage_mission_route_job_idx",
                sparse=True,
            ),
        ]

    model_config = ConfigDict(extra="allow")


class McpAuditEvent(Document):
    """Redacted operational record for one Every Street MCP invocation."""

    request_id: Indexed(str)
    subject_hash: str | None = None
    tool_name: Indexed(str)
    outcome: str
    duration_ms: int
    result_count: int | None = None
    action_type: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime

    @field_validator("created_at", "expires_at", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "mcp_audit_events"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("created_at", -1)],
                name="mcp_audit_created_idx",
            ),
            IndexModel(
                [("expires_at", 1)],
                name="mcp_audit_ttl_idx",
                expireAfterSeconds=0,
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageStatusEvent(Document):
    """An explicit owner-authored coverage-state adjustment."""

    area_id: Indexed(PydanticObjectId)
    area_version: int
    action: str
    source: str = "manual"
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    segment_ids: list[str] = Field(default_factory=list)
    coverage_before: float | None = None
    coverage_after: float | None = None
    driven_miles_before: float | None = None
    driven_miles_after: float | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("occurred_at", "created_at", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_status_events"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("area_version", 1), ("occurred_at", -1)],
                name="coverage_status_event_chronology_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class CoverageJournalRollup(Document):
    """Materialized, current-network read model for the Coverage Journal."""

    area_id: Indexed(PydanticObjectId)
    area_version: int
    revision: int = 0
    status: str = "ready"
    built_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    through_trip_endtime: datetime | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("built_at", "through_trip_endtime", mode="before")
    @classmethod
    def parse_datetime_fields(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return parse_timestamp(v)

    class Settings:
        name = "coverage_journal_rollups"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("area_id", 1), ("area_version", 1)],
                name="coverage_journal_rollup_unique_idx",
                unique=True,
            ),
        ]

    model_config = ConfigDict(extra="allow")


class Job(Document):
    """Unified job status tracking for all background work."""

    # Identity
    job_type: str
    operation_id: str | None = None
    task_id: str | None = None
    owner_key: str | None = None
    area_id: PydanticObjectId | None = None
    location: str | None = None
    location_id: str | None = None

    # State
    status: str = "pending"
    stage: str = "Queued"
    progress: float = 0.0
    message: str = ""

    # Timing
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime | None = None
    expires_at: datetime | None = None

    # Error handling
    error: str | None = None
    retry_count: int = 0
    max_retries: int = 3

    # Extra payloads
    metadata: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] | None = None
    spec: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None

    class Settings:
        name = "jobs"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("job_type", 1)], name="jobs_type_idx"),
            IndexModel([("operation_id", 1)], name="jobs_operation_idx"),
            IndexModel([("task_id", 1)], name="jobs_task_idx"),
            IndexModel([("owner_key", 1)], name="jobs_owner_idx"),
            IndexModel(
                [("area_id", 1), ("job_type", 1)],
                name="jobs_area_type_idx",
            ),
            IndexModel([("status", 1)], name="jobs_status_idx"),
            IndexModel([("created_at", -1)], name="jobs_created_idx"),
        ]

    model_config = ConfigDict(extra="allow")


class TaskConfig(Document):
    """Task configuration document for scheduled tasks."""

    id: str | PydanticObjectId | None = Field(default=None, alias="_id")
    task_id: Indexed(str) | None = None
    enabled: bool = True
    interval_minutes: int | None = None
    last_run: datetime | None = None
    next_run: datetime | None = None
    status: str | None = None
    last_updated: datetime | None = None
    config: dict[str, Any] = Field(default_factory=dict)

    class Settings:
        name = "task_config"

    model_config = ConfigDict(extra="allow")


class TaskHistory(Document):
    """Task execution history document."""

    # Use string ID for celery task IDs (UUID strings)
    id: str | None = Field(default=None, alias="_id")
    task_id: Indexed(str) | None = None
    timestamp: Indexed(datetime, index_type=-1) | None = None
    status: str | None = None
    duration_seconds: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    manual_run: bool | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    runtime: float | None = None

    class Settings:
        name = "task_history"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("task_id", 1), ("timestamp", -1)],
                name="task_history_task_timestamp_idx",
            ),
        ]

    model_config = ConfigDict(extra="allow")


class GasFillup(Document):
    """Gas fillup record document."""

    imei: Indexed(str) | None = None
    vin: str | None = None
    fillup_time: Indexed(datetime) | None = None
    gallons: float | None = None
    price_per_gallon: float | None = None
    total_cost: float | None = None
    odometer: float | None = None
    odometer_source: str | None = None
    odometer_is_estimated: bool = False
    entry_source: str | None = None
    fillup_time_source: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    is_full_tank: bool = True
    missed_previous: bool = False

    # Derived MPG fields (maintained by FillupService).
    previous_odometer: float | None = None
    miles_since_last_fillup: float | None = None
    calculated_mpg: float | None = None

    detected_automatically: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None

    class Settings:
        name = "gas_fillups"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("imei", 1), ("fillup_time", -1)],
                name="gas_fillups_imei_time_idx",
            ),
            IndexModel(
                [("fillup_time", -1)],
                name="gas_fillups_fillup_time_idx",
            ),
            IndexModel([("vin", 1)], name="gas_fillups_vin_idx", sparse=True),
        ]

    model_config = ConfigDict(extra="allow")


class Vehicle(Document):
    """Fleet Registry record for a Bouncie Device and optional Vehicle metadata."""

    imei: str
    vin: str | None = None
    custom_name: str | None = None
    make: str | None = None
    model: str | None = None
    year: int | None = None
    bouncie_nickname: str | None = None
    standard_engine: str | None = None
    last_synced_at: datetime | None = None
    bouncie_data: dict[str, Any] | None = None
    is_active: bool = True
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # Odometer tracking
    odometer_reading: float | None = None  # Current/last known odometer reading
    odometer_source: str | None = None  # 'manual', 'estimated', 'bouncie_untrusted'
    odometer_is_estimated: bool = False
    odometer_updated_at: datetime | None = None  # When odometer was last updated

    @field_validator("imei", mode="before")
    @classmethod
    def normalize_imei(cls, value: Any) -> str:
        imei = str(value or "").strip()
        if not imei:
            msg = "Vehicle IMEI is required"
            raise ValueError(msg)
        return imei

    class Settings:
        name = "vehicles"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel(
                [("imei", 1)],
                name="vehicles_imei_unique_idx",
                unique=True,
            ),
            IndexModel([("vin", 1)], name="vehicles_vin_idx", unique=True, sparse=True),
            IndexModel([("is_active", 1)], name="vehicles_is_active_idx"),
        ]

    model_config = ConfigDict(extra="allow")


class SetupStepState(BaseModel):
    """State tracking for each setup wizard step."""

    status: str = "not_started"
    progress: float = 0.0
    interruptible: bool = True
    in_flight: bool = False
    lock_owner: str | None = None
    idempotency_key: str | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="allow")


class SetupSession(Document):
    """Persistent setup wizard session state."""

    scope_key: Indexed(str, unique=True)
    status: str = "not_started"
    current_step: str = "welcome"
    step_states: dict[str, SetupStepState] = Field(default_factory=dict)
    idempotency_keys: dict[str, str] = Field(default_factory=dict)
    version: int = 1

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    last_seen_at: datetime | None = None

    active_client_id: str | None = None
    active_client_last_seen_at: datetime | None = None

    class Settings:
        name = "setup_sessions"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("status", 1)], name="setup_sessions_status_idx"),
            IndexModel([("updated_at", -1)], name="setup_sessions_updated_idx"),
        ]

    model_config = ConfigDict(extra="allow")


class AppSettings(Document):
    """
    Application settings document.

    Stores UI preferences and user-facing configuration.
    """

    id: str = Field(default="default", alias="_id")
    updated_at: datetime | None = None
    setup_completed: bool = False
    setup_completed_at: datetime | None = None

    # UI Preferences
    bouncieLiveTrackingEnabled: bool = False
    highlightRecentTrips: bool = True
    autoCenter: bool = True
    mapTripsWithinCoverageOnly: bool = False
    tripLayersUseHeatmap: bool = True
    mapTerrainReliefEnabled: bool = False
    geocodeTripsOnFetch: bool = True
    mapMatchTripsOnFetch: bool = False
    mapMatchingProviderPolicy: str = "auto"

    # User Locale
    user_timezone: str = "America/Chicago"

    # Map Configuration
    map_provider: MapProvider = MapProvider.SELF_HOSTED
    mapbox_token: str | None = None
    google_maps_api_key: str | None = None

    # Nominatim (Geocoding) Configuration
    nominatim_user_agent: str = "Every Street/1.0"

    # OSM Data Configuration
    geofabrik_mirror: str = "https://download.geofabrik.de"
    osm_extracts_path: str = "/osm"

    # Map Coverage Configuration (imperial units)
    mapCoverageMode: str = "trips"
    mapCoverageBufferMiles: float = 10.0
    mapCoverageSimplifyFeet: float = 150.0
    mapCoverageMaxPointsPerTrip: int = 2000
    mapCoverageBatchSize: int = 200
    coverageIncludeServiceRoads: bool = True
    streetCoverageTripMode: str = "both"

    # Logs
    # When set, server log queries should hide entries older than this cutoff.
    serverLogsCutoff: datetime | None = None

    class Settings:
        name = "app_settings"
        use_state_management = True

    model_config = ConfigDict(extra="allow")


class ServerLog(Document):
    """Server log document for MongoDB logging handler."""

    timestamp: Indexed(datetime, index_type=-1) | None = None
    level: str | None = None
    logger_name: str | None = None
    message: str | None = None
    pathname: str | None = None
    lineno: int | None = None
    funcName: str | None = None
    exc_info: str | None = None

    class Settings:
        name = "server_logs"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("level", 1)], name="server_logs_level_idx"),
            IndexModel(
                [("timestamp", 1)],
                name="server_logs_ttl_idx",
                expireAfterSeconds=30 * 24 * 60 * 60,
            ),
        ]

    model_config = ConfigDict(extra="allow")


class BouncieCredentials(Document):
    """Bouncie API credentials document."""

    id: str = "bouncie_credentials"
    client_id: str | None = None
    client_secret: str | None = None
    redirect_uri: str | None = None
    authorization_code: str | None = None
    oauth_state: str | None = None
    oauth_state_expires_at: float | None = None
    last_auth_error: str | None = None
    last_auth_error_detail: str | None = None
    last_auth_error_at: float | None = None
    webhook_key: str | None = None
    last_webhook_at: datetime | None = None
    last_webhook_event_type: str | None = None
    webhook_id: str | None = None
    webhook_name: str | None = None
    webhook_url: str | None = None
    webhook_active: bool | None = None
    webhook_updated_at: datetime | None = None
    webhook_last_checked_at: datetime | None = None
    webhook_last_error: str | None = None
    fetch_concurrency: int = BOUNCIE_FETCH_CONCURRENCY_DEFAULT
    access_token: str | None = None
    expires_at: float | None = None

    class Settings:
        name = "bouncie_credentials"
        indexes: ClassVar[list[IndexModel]] = [IndexModel([("id", 1)], unique=True)]

    model_config = ConfigDict(extra="allow")


class CountyVisitedCache(Document):
    """Cache document for visited county data."""

    # Use string ID to match the existing pattern with "visited_counties" as _id
    id: str = Field(default="visited_counties", alias="_id")
    counties: dict[str, Any] = Field(default_factory=dict)
    stopped_counties: dict[str, Any] = Field(default_factory=dict)
    state_rollups: dict[str, Any] = Field(default_factory=dict)
    total_counties: int = 0
    trips_analyzed: int = 0
    updated_at: datetime | None = None
    calculation_time_seconds: float | None = None
    last_job_id: str | None = None

    class Settings:
        name = "county_visited_cache"

    model_config = ConfigDict(extra="allow")


class CityBoundary(Document):
    """Canonical city/place boundary document for geo coverage."""

    id: str = Field(..., alias="_id")
    name: str
    state_fips: str
    state_name: str | None = None
    territory_code: str | None = None
    classfp: str | None = None
    centroid: list[float] | None = None
    bbox: list[float] | None = None
    geometry: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    updated_at: datetime | None = None

    class Settings:
        name = "city_boundaries"
        indexes: ClassVar[list[IndexModel]] = [
            IndexModel([("state_fips", 1)], name="city_boundaries_state_fips_idx"),
            IndexModel([("geometry", "2dsphere")], name="city_boundaries_geo_idx"),
        ]

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
    )


class CityVisitedCache(Document):
    """Cache document for visited city/place data."""

    id: str = Field(default="visited_cities", alias="_id")
    cities: dict[str, Any] = Field(default_factory=dict)
    stopped_cities: dict[str, Any] = Field(default_factory=dict)
    state_rollups: dict[str, Any] = Field(default_factory=dict)
    total_visited: int = 0
    total_stopped: int = 0
    total_cities: int = 0
    trips_analyzed: int = 0
    updated_at: datetime | None = None
    calculation_time_seconds: float | None = None
    last_job_id: str | None = None

    class Settings:
        name = "city_visited_cache"

    model_config = ConfigDict(extra="allow")


class StateBoundaryCache(Document):
    """Cached state/territory feature collection for map rendering."""

    id: str = Field(default="states_boundaries", alias="_id")
    source: str | None = None
    feature_collection: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime | None = None

    class Settings:
        name = "state_boundary_cache"

    model_config = ConfigDict(extra="allow")


class CountyTopology(Document):
    """County TopoJSON topology data document."""

    # Use string ID for topology variant IDs like "counties_10m"
    id: str = Field(..., alias="_id")
    projection: str | None = None
    source: str | None = None
    topology: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime | None = None

    class Settings:
        name = "county_topology"

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
    )


# List of all document models for Beanie initialization
ALL_DOCUMENT_MODELS = [
    Trip,
    TripMobilityProfile,
    H3StreetLabelCache,
    RecurringRoute,
    TripIngestIssue,
    OsmData,
    Place,
    PlacePreviewImage,
    TaskConfig,
    TaskHistory,
    GasFillup,
    Vehicle,
    SetupSession,
    AppSettings,
    ServerLog,
    BouncieCredentials,
    CountyVisitedCache,
    CityBoundary,
    CityVisitedCache,
    StateBoundaryCache,
    CountyTopology,
    # Coverage system models
    CoverageArea,
    GeneratedRoute,
    CoverageState,
    CoverageDriveEvent,
    CoverageGoal,
    CoverageMission,
    CoverageStatusEvent,
    CoverageJournalRollup,
    CoverageOverride,
    CoverageJournalEntry,
    McpAuditEvent,
    Job,
    Street,
    # Map data management models
    MapServiceConfig,
    GeoServiceHealth,
]
