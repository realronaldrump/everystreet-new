"""Anonymous MCP server and ChatGPT App resources for Every Street."""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from beanie import PydanticObjectId
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from analytics.services.dashboard_service import DashboardService
from analytics.services.trip_analytics_service import TripAnalyticsService
from core import live_tracking
from core.auth import get_session_secret
from core.redis import get_shared_redis
from db.aggregation import aggregate_to_list
from db.models import (
    CoverageArea,
    CoverageState,
    McpAuditEvent,
    Place,
    RecurringRoute,
    Street,
    Trip,
)
from gas.services.statistics_service import StatisticsService
from geo_coverage.services.geo_coverage_service import GeoCoverageService
from recurring_routes.services.service import serialize_route_summary
from street_coverage.intelligence import CoverageIntelligenceService
from tracking.services.tracking_service import TrackingService

from .analysis import Dataset, Query, query_data
from .coverage import NO_TRAVERSALS, history, traversal_stats
from .fuel import FuelFillupInput, fuel_logging_context, save_fuel_fillup
from .missions import missions
from .photo_metadata import FuelPhoto, inspect_photos
from .quality import quality_report
from .records import place_names, vehicle_ids, vehicle_key
from .regions import explore
from .security import ExactMcpPathAdapter, OpenAIMtlsProxyGuard
from .stops import visits
from .trip_data import (
    DETAIL_PROJECTION,
    SUMMARY_PROJECTION,
    TrackSource,
    TripProximity,
    sample_page,
    trip_details,
    trip_sample,
    trip_summary,
)
from .vehicles import vehicle_history
from .windows import (
    DEFAULT_ZONE,
    boundary,
    bounds,
    date_query as _date_query,
    window_info,
    zone,
)

SERVER_NAME = "every-street-intelligence"
SERVER_VERSION = "2.0.0"
PUBLIC_APP_URL = "https://www.everystreet.me"
ACTION_RESOURCE_URI = "ui://every-street/action-review-v1.html"
ACTION_MAX_AGE_SECONDS = 10 * 60
AUDIT_TTL_DAYS = 30
TOOL_COUNT = 25
MODEL_TOOL_COUNT = 24

NOAUTH = [{"type": "noauth"}]
READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
WRITE_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

mcp = FastMCP(
    SERVER_NAME,
    instructions=(
        "Every Street contains one owner's historical driving, live Redis trip state, "
        "street coverage, places, recurring routes, and vehicle economics. Use read "
        "tools before preparing an action. Calendar dates are inclusive in America/Denver by default, "
        "explicit timestamp ends are exclusive. Use get_data_quality before assuming data is complete. "
        "Use query_driving_data for grouped questions and joins, get_visit_history for parking, "
        "get_coverage_history for area changes and get_vehicle_history for calibration. "
        "Find historical trip IDs with find_trips. "
        "Use get_trip_details for exact endpoints and ordered GPS pages. Follow "
        "track.next_offset using the same trip_id and track_source. Report per-point times "
        "and speeds only when stored in samples. Never imply that a live trip is historical "
        "or persisted. Writes require prepare_every_street_action followed by a user "
        "click in the action-review widget for goals and missions. For gas photos, "
        "Marquise (the Nissan) is always implied. Read get_fuel_logging_context, "
        "extract the numbers visually, inspect original photo timestamps using "
        "inspect_fuel_photos when files are available, then use log_gas_fillup when "
        "the owner asks to log them. Assume a full tank unless told partial. Never "
        "guess missing readings or use upload time as capture time. Ask briefly "
        "about missing dates or conflicting readings. Fuel writes use the host's "
        "normal write-tool approval."
    ),
    website_url=PUBLIC_APP_URL,
    host="0.0.0.0",
    streamable_http_path="/",
    stateless_http=True,
    json_response=True,
)


def _tool_meta(
    *,
    resource_uri: str | None = None,
    visibility: list[str] | None = None,
    invoking: str,
    invoked: str,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "securitySchemes": NOAUTH,
        "ui": {"visibility": visibility or ["model", "app"]},
        "openai/toolInvocation/invoking": invoking,
        "openai/toolInvocation/invoked": invoked,
    }
    if resource_uri:
        meta["ui"]["resourceUri"] = resource_uri
        meta["openai/outputTemplate"] = resource_uri
        meta["openai/widgetAccessible"] = True
    return meta


def _result(
    summary: str,
    structured: dict[str, Any],
    *,
    hidden: dict[str, Any] | None = None,
) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structuredContent=structured,
        _meta=hidden or {},
    )


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, PydanticObjectId):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)


async def _audit(
    tool_name: str,
    started: float,
    *,
    outcome: str = "success",
    result_count: int | None = None,
    action_type: str | None = None,
) -> None:
    now = datetime.now(UTC)
    try:
        await McpAuditEvent(
            request_id=str(uuid.uuid4()),
            subject_hash=hashlib.sha256(b"anonymous").hexdigest()[:16],
            tool_name=tool_name,
            outcome=outcome,
            duration_ms=max(int((time.monotonic() - started) * 1000), 0),
            result_count=result_count,
            action_type=action_type,
            created_at=now,
            expires_at=now + timedelta(days=AUDIT_TTL_DAYS),
        ).insert()
    except Exception:
        # Audit persistence must never turn a successful read into a failed tool call.
        return


async def _start_tool(tool_name: str, *, limit: int = 60) -> float:
    """Apply a global anonymous per-tool minute limit and return a timer."""

    redis = await get_shared_redis()
    window = int(time.time() // 60)
    key = f"mcp:rate:{tool_name}:{window}"
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, 90)
    if count > limit:
        raise ValueError(
            f"Every Street rate limit reached for {tool_name}; retry next minute"
        )
    return time.monotonic()


def _action_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        get_session_secret(), salt="every-street-mcp-action-v1"
    )


def _load_action_token(token: str) -> dict[str, Any]:
    try:
        payload = _action_serializer().loads(token, max_age=ACTION_MAX_AGE_SECONDS)
    except SignatureExpired as exc:
        raise ValueError("Action review expired; prepare it again") from exc
    except BadSignature as exc:
        raise ValueError("Action review token is invalid") from exc
    if not isinstance(payload, dict) or payload.get("nonce") is None:
        raise ValueError("Action review token is invalid")
    return payload


def _parse_target_date(value: Any) -> datetime | None:
    if value in {None, ""}:
        return None
    raw = str(value).strip()
    instant = boundary(raw, DEFAULT_ZONE, end=True)
    return instant - timedelta(microseconds=1) if len(raw) == 10 else instant


async def _validate_action_arguments(
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    normalized = dict(arguments)
    if action == "save_coverage_goal":
        area_id = PydanticObjectId(str(normalized["area_id"]))
        if await CoverageArea.get(area_id) is None:
            raise ValueError("Coverage area not found")
        percentage = float(normalized.get("target_percentage", 100.0))
        minutes = int(normalized.get("preferred_mission_minutes", 90))
        if not 1 <= percentage <= 100:
            raise ValueError("Target percentage must be between 1 and 100")
        if not 15 <= minutes <= 480:
            raise ValueError("Preferred mission minutes must be between 15 and 480")
        target_date = _parse_target_date(normalized.get("target_date"))
        normalized.update(
            {
                "area_id": str(area_id),
                "target_percentage": percentage,
                "preferred_mission_minutes": minutes,
                "target_date": target_date.isoformat() if target_date else None,
            }
        )
    elif action == "create_coverage_mission":
        area_id = PydanticObjectId(str(normalized["area_id"]))
        area = await CoverageArea.get(area_id)
        if area is None:
            raise ValueError("Coverage area not found")
        segment_ids = list(
            dict.fromkeys(str(value) for value in normalized["segment_ids"] if value)
        )
        if not 1 <= len(segment_ids) <= 500:
            raise ValueError("Mission must contain between 1 and 500 segments")
        if int(normalized["expected_area_version"]) != area.area_version:
            raise ValueError("Coverage area changed; refresh mission recommendations")
        if int(normalized["expected_journal_revision"]) != int(
            area.journal_revision or 0
        ):
            raise ValueError("Coverage changed; refresh mission recommendations")
        normalized.update({"area_id": str(area_id), "segment_ids": segment_ids})
    else:
        mission_id = PydanticObjectId(str(normalized["mission_id"]))
        await CoverageIntelligenceService.get_mission(mission_id)
        normalized["mission_id"] = str(mission_id)
    return normalized


async def _consume_action_nonce(nonce: str) -> None:
    redis = await get_shared_redis()
    accepted = await redis.set(
        f"mcp:action:{nonce}",
        "committed",
        ex=ACTION_MAX_AGE_SECONDS,
        nx=True,
    )
    if not accepted:
        raise ValueError("This action was already committed")


@mcp.tool(
    title="Get Every Street snapshot",
    description="Summarize historical driving, street coverage, places, recurring routes, and live-drive state.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Summarizing Every Street…", invoked="Snapshot ready"),
    structured_output=False,
)
async def get_every_street_snapshot() -> CallToolResult:
    started = await _start_tool("get_every_street_snapshot")
    areas = (
        await CoverageArea.find_all().sort(-CoverageArea.coverage_percentage).to_list()
    )
    trip_count = await Trip.find(
        {"source": "bouncie", "inactive": {"$ne": True}, "invalid": {"$ne": True}},
    ).count()
    place_count = await Place.find_all().count()
    recurring_count = await RecurringRoute.find(
        {"is_recurring": True, "is_active": True, "is_hidden": {"$ne": True}},
    ).count()
    live = await TrackingService.get_active_trip()
    structured = {
        "as_of": datetime.now(UTC).isoformat(),
        "historical_trip_count": trip_count,
        "place_count": place_count,
        "recurring_route_count": recurring_count,
        "live_drive_active": bool(live),
        "live_tracking_enabled": await live_tracking.is_enabled(),
        "coverage_areas": [
            {
                "id": str(area.id),
                "name": area.display_name,
                "status": area.status,
                "coverage_percentage": round(float(area.coverage_percentage or 0.0), 3),
                "driven_miles": round(float(area.driven_length_miles or 0.0), 3),
                "driveable_miles": round(float(area.driveable_length_miles or 0.0), 3),
            }
            for area in areas
        ],
    }
    await _audit("get_every_street_snapshot", started, result_count=len(areas))
    return _result(
        f"Every Street has {trip_count:,} historical trips and {len(areas)} coverage areas.",
        structured,
    )


@mcp.tool(
    title="Analyze driving history",
    description="Analyze driving totals and time patterns for a vehicle and window. Date-only start and end include both local days (Denver default). ISO timestamp ends are exclusive. Get vehicle IDs from get_vehicle_history.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Analyzing driving…", invoked="Driving analysis ready"),
    structured_output=False,
)
async def analyze_driving_history(
    preset: Literal[
        "last_7_days",
        "last_30_days",
        "last_90_days",
        "year_to_date",
        "all_time",
        "custom",
    ] = "last_30_days",
    start: str | None = None,
    end: str | None = None,
    timezone: str = DEFAULT_ZONE,
    vehicle_id: str | None = None,
) -> CallToolResult:
    started = await _start_tool("analyze_driving_history", limit=10)
    query, start_at, end_at = _date_query(preset, start, end, timezone)
    if vehicle_id is not None:
        query["imei"] = await vehicle_key(vehicle_id)
    insights = await DashboardService.get_driving_insights(
        query,
        include_movement=False,
    )
    patterns = await TripAnalyticsService.get_trip_analytics(query)
    structured = {
        "window": {
            "preset": "custom" if start or end else preset,
            **window_info(start_at, end_at, timezone),
        },
        "insights": insights,
        "patterns": patterns,
    }
    await _audit("analyze_driving_history", started)
    return _result(
        f"Driving analysis for {structured['window']['preset']} is ready.", structured
    )


@mcp.tool(
    title="Find historical trips",
    description="Find historical trips by vehicle_id and date (both dates inclusive in Denver by default, timestamp end exclusive), origin or destination name/address, recurring route ID, or proximity to a GPS coordinate along the route, at departure, or at arrival. Results are newest first, or nearest first with near. Follow next_offset with the same filters. Use a returned ID with get_trip_details for exact coordinates and telemetry.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Finding trips…", invoked="Trips found"),
    structured_output=False,
)
async def find_trips(
    preset: Literal[
        "last_7_days",
        "last_30_days",
        "last_90_days",
        "year_to_date",
        "all_time",
        "custom",
    ] = "last_30_days",
    start: str | None = None,
    end: str | None = None,
    destination: str | None = None,
    limit: int = 20,
    offset: int = 0,
    origin: str | None = None,
    recurring_route_id: str | None = None,
    near: TripProximity | None = None,
    timezone: str = DEFAULT_ZONE,
    vehicle_id: str | None = None,
) -> CallToolResult:
    started = await _start_tool("find_trips")
    query, start_at, end_at = _date_query(preset, start, end, timezone)
    if vehicle_id is not None:
        query["imei"] = await vehicle_key(vehicle_id)
    names = await place_names()
    vehicles = await vehicle_ids()
    filters = []
    for term, id_field, fields in (
        (
            origin,
            "startPlaceId",
            (
                "startPlaceName",
                "startLocation.name",
                "startLocation.address",
                "startLocation.formatted_address",
                "startLocation.formattedAddress",
                "startLocation",
            ),
        ),
        (
            destination,
            "destinationPlaceId",
            (
                "destinationPlaceName",
                "destination.name",
                "destination.address",
                "destination.formatted_address",
                "destination.formattedAddress",
                "destination",
            ),
        ),
    ):
        if term and term.strip():
            pattern = {"$regex": re.escape(term.strip()), "$options": "i"}
            matching_ids = [
                pid
                for pid, name in names.items()
                if term.strip().casefold() in (name or "").casefold()
            ]
            filters.append(
                {
                    "$or": [{field: pattern} for field in fields]
                    + [{id_field: {"$in": matching_ids}}]
                }
            )
    if filters:
        query["$and"] = filters
    if recurring_route_id:
        query["recurringRouteId"] = PydanticObjectId(recurring_route_id)
    if offset < 0:
        raise ValueError("Offset must be nonnegative")
    limit = min(max(int(limit), 1), 50)
    if near:
        selection = near.near_stage(query)
        projection = {**SUMMARY_PROJECTION, "distance_to_query_meters": 1}
        ordering = {"distance_to_query_meters": 1, "_id": -1}
    else:
        selection = {"$match": query}
        projection = SUMMARY_PROJECTION
        ordering = {"startTime": -1, "_id": -1}
    rows = await aggregate_to_list(
        Trip,
        [
            selection,
            {"$project": projection},
            {"$sort": ordering},
            {"$skip": offset},
            {"$limit": limit + 1},
        ],
        length=limit + 1,
    )
    trips = rows[:limit]
    structured = {
        "window": {
            "preset": "custom" if start or end else preset,
            **window_info(start_at, end_at, timezone),
        },
        "trips": [trip_summary(trip, names, vehicles) for trip in trips],
        "offset": offset,
        "has_more": len(rows) > limit,
        "next_offset": offset + limit if len(rows) > limit else None,
    }
    await _audit("find_trips", started, result_count=len(trips))
    return _result(f"Found {len(trips)} historical trips.", structured)


@mcp.tool(
    title="Get historical trip details and coordinates",
    description=(
        "Read trip metrics, geocoded endpoints and a full-precision page of coordinates by trip or transaction ID. "
        "Choose track_source: raw = recorded GPS geometry, matched = road-snapped geometry, "
        "display = processed display geometry, samples = stored observations with timestamps and speeds when available. "
        "Geometry pairs are [longitude, latitude] in WGS84. Preserve segment breaks. "
        "Check point_counts for available sources. Repeat with the same source and track.next_offset until null."
    ),
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Loading trip…", invoked="Trip ready"),
    structured_output=False,
)
async def get_trip_details(
    trip_id: str, track_source: TrackSource = "raw", offset: int = 0, limit: int = 50
) -> CallToolResult:
    started = await _start_tool("get_trip_details")
    collection = Trip.get_pymongo_collection()
    row = None
    if PydanticObjectId.is_valid(trip_id):
        row = await collection.find_one(
            {"_id": PydanticObjectId(trip_id)}, DETAIL_PROJECTION
        )
    if row is None:
        row = await collection.find_one({"transactionId": trip_id}, DETAIL_PROJECTION)
    if row is None:
        raise ValueError("Historical trip not found")
    details = trip_details(
        row, track_source, offset, limit, await place_names(), await vehicle_ids()
    )
    await _audit("get_trip_details", started, result_count=1)
    return _result(
        f"Historical trip details and {details['track']['returned']} of "
        f"{details['track']['total']} {track_source} points.",
        details,
    )


@mcp.tool(
    title="Analyze places",
    description="List saved places with trip counts and IDs. Set include_geometry to read their stored GeoJSON boundaries.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Analyzing places…", invoked="Places ready"),
    structured_output=False,
)
async def analyze_places(
    limit: int = 50, include_geometry: bool = False
) -> CallToolResult:
    started = await _start_tool("analyze_places", limit=10)
    places = (
        await Place.find_all().sort(Place.name).limit(min(max(limit, 1), 100)).to_list()
    )
    rows = []
    for place in places:
        place_id = str(place.id)
        visit_count = await Trip.find(
            {
                "source": "bouncie",
                "inactive": {"$ne": True},
                "$or": [
                    {"destinationPlaceId": place_id},
                    {"startPlaceId": place_id},
                ],
            },
        ).count()
        rows.append(
            {
                "id": place_id,
                "name": place.name,
                "trip_count": visit_count,
                **({"geometry": place.geometry} if include_geometry else {}),
            }
        )
    rows.sort(key=lambda row: (-int(row["trip_count"]), str(row["name"])))
    await _audit("analyze_places", started, result_count=len(rows))
    return _result(
        f"Analyzed {len(rows)} saved places.",
        {"places": rows},
    )


@mcp.tool(
    title="Analyze recurring routes",
    description="Page active recurring routes by frequency. Includes durations, fuel and costs. Use include_inactive for retired templates and next_offset with identical filters.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Analyzing recurring routes…", invoked="Routes ready"),
    structured_output=False,
)
async def analyze_recurring_routes(
    include_hidden: bool = False,
    limit: int = 30,
    offset: int = 0,
    include_inactive: bool = False,
) -> CallToolResult:
    started = await _start_tool("analyze_recurring_routes", limit=40)
    query: dict[str, Any] = {"is_recurring": True}
    if not include_hidden:
        query["is_hidden"] = {"$ne": True}
    if not include_inactive:
        query["is_active"] = True
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("Use a nonnegative offset and limit of 1 to 50")
    total = await RecurringRoute.find(query).count()
    routes = (
        await RecurringRoute.find(query)
        .sort([("trip_count", -1), ("_id", 1)])
        .skip(offset)
        .limit(limit)
        .to_list()
    )
    rows = []
    for route in routes:
        row = serialize_route_summary(route)
        row.pop("preview_svg_path", None)
        rows.append({**row, "is_active": route.is_active})
    await _audit("analyze_recurring_routes", started, result_count=len(rows))
    return _result(
        f"Read {len(rows)} of {total} recurring routes.",
        {
            "routes": rows,
            "offset": offset,
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
        },
    )


@mcp.tool(
    title="Get geographic coverage",
    description="Summarize states, counties, and cities visited from historical trip processing.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Loading geographic coverage…", invoked="Coverage ready"),
    structured_output=False,
)
async def get_geographic_coverage() -> CallToolResult:
    started = await _start_tool("get_geographic_coverage", limit=10)
    summary = await GeoCoverageService.get_summary()
    await _audit("get_geographic_coverage", started)
    return _result("Geographic coverage summary is ready.", summary)


@mcp.tool(
    title="List street coverage areas",
    description="List current street coverage areas with versions, progress, and remaining miles.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Loading coverage areas…", invoked="Areas ready"),
    structured_output=False,
)
async def list_coverage_areas() -> CallToolResult:
    started = await _start_tool("list_coverage_areas")
    areas = await CoverageArea.find_all().sort(CoverageArea.display_name).to_list()
    rows = [
        {
            "id": str(area.id),
            "name": area.display_name,
            "status": area.status,
            "area_version": area.area_version,
            "journal_revision": int(area.journal_revision or 0),
            "coverage_percentage": round(float(area.coverage_percentage or 0.0), 3),
            "driveable_miles": round(float(area.driveable_length_miles or 0.0), 3),
            "driven_miles": round(float(area.driven_length_miles or 0.0), 3),
            "remaining_miles": round(
                max(
                    float(area.driveable_length_miles or 0.0)
                    - float(area.driven_length_miles or 0.0),
                    0.0,
                ),
                3,
            ),
        }
        for area in areas
    ]
    await _audit("list_coverage_areas", started, result_count=len(rows))
    return _result(f"Found {len(rows)} coverage areas.", {"areas": rows})


@mcp.tool(
    title="Get coverage intelligence",
    description="Get a coverage area's goal, deterministic pace forecast, required pace, and active mission.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Forecasting coverage…", invoked="Forecast ready"),
    structured_output=False,
)
async def get_coverage_intelligence(
    area_id: str, timezone: str = DEFAULT_ZONE
) -> CallToolResult:
    started = await _start_tool("get_coverage_intelligence", limit=10)
    intelligence = await CoverageIntelligenceService.get_intelligence(
        PydanticObjectId(area_id),
        timezone=zone(timezone).key,
    )
    await _audit("get_coverage_intelligence", started, result_count=1)
    return _result(
        f"Coverage intelligence for {intelligence['area']['display_name']} is ready.",
        intelligence,
    )


@mcp.tool(
    title="Recommend coverage missions",
    description="Plan up to five navigable Valhalla car routes maximizing predicted new miles. Supply start and optional end coordinates (defaults to round trip), preferred_minutes total cap and max_additional_minutes above the direct drive. Repeat with route_index for paged directions and geometry. Estimates only.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Planning coverage missions…", invoked="Missions ready"),
    structured_output=False,
)
async def recommend_coverage_missions(
    area_id: str,
    preferred_minutes: int = 90,
    start_lat: float | None = None,
    start_lon: float | None = None,
    end_lat: float | None = None,
    end_lon: float | None = None,
    max_additional_minutes: float | None = None,
    route_index: int | None = None,
    offset: int = 0,
    limit: int = 100,
) -> CallToolResult:
    started = await _start_tool("recommend_coverage_missions", limit=10)
    recommendations = await missions(
        area_id,
        preferred_minutes,
        start_lat,
        start_lon,
        end_lat,
        end_lon,
        max_additional_minutes,
        route_index,
        offset,
        limit,
    )
    await _audit(
        "recommend_coverage_missions",
        started,
        result_count=len(recommendations["recommendations"]),
    )
    return _result(
        f"Prepared {len(recommendations['recommendations'])} coverage mission candidates.",
        recommendations,
    )


@mcp.tool(
    title="Get live drive",
    description="Read the current ephemeral drive, latest recorded location and a page of timestamped samples. Use offset and limit (1 to 250) for earlier or later samples. Live state can change between calls.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Checking live drive…",
        invoked="Live drive checked",
    ),
    structured_output=False,
)
async def get_live_drive(offset: int = 0, limit: int = 50) -> CallToolResult:
    started = await _start_tool("get_live_drive")
    if not await live_tracking.is_enabled():
        await _audit("get_live_drive", started, result_count=0)
        return _result(
            live_tracking.DISABLED_MESSAGE,
            {"active": False, "enabled": False},
        )
    live = await TrackingService.get_active_trip()
    if not live:
        await _audit("get_live_drive", started, result_count=0)
        return _result("No drive is currently active.", {"active": False})
    samples = live.get("coordinates") or []
    structured = {
        "active": True,
        "transaction_id": live.get("transactionId"),
        "status": live.get("status"),
        "start_time": live.get("startTime"),
        "last_update": live.get("lastUpdate"),
        "distance_miles": live.get("distance"),
        "current_speed_mph": live.get("currentSpeed"),
        "maximum_speed_mph": live.get("maxSpeed"),
        "points_recorded": live.get("pointsRecorded"),
        "ephemeral": True,
        "latest_sample": trip_sample(samples[-1]) if samples else None,
        "track": sample_page(samples, offset, limit),
    }
    await _audit("get_live_drive", started, result_count=1)
    return _result(
        "A live Redis-backed drive is active.",
        structured,
    )


@mcp.tool(
    title="Get vehicle economics",
    description="Summarize fillups, fuel economy, fuel cost, and cost per mile for a date range.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Calculating vehicle economics…", invoked="Economics ready"
    ),
    structured_output=False,
)
async def get_vehicle_economics(
    start_date: str | None = None,
    end_date: str | None = None,
    vehicle_id: str | None = None,
    timezone: str = DEFAULT_ZONE,
) -> CallToolResult:
    started = await _start_tool("get_vehicle_economics", limit=10)
    low, high = bounds(start_date, end_date, timezone)
    result = await StatisticsService.get_gas_statistics(
        imei=await vehicle_key(vehicle_id),
        start_date=low.isoformat() if low else None,
        end_date=(high - timedelta(milliseconds=1)).isoformat() if high else None,
    )
    result.pop("imei", None)
    result.update(vehicle_id=vehicle_id, window=window_info(low, high, timezone))
    await _audit("get_vehicle_economics", started)
    return _result("Vehicle economics are ready.", result)


@mcp.tool(
    title="Get Marquise fuel logging context",
    description="Start a photo-to-fill-up workflow: automatically find Marquise, the owner's Nissan, and return units, account timezone, and five recent fill-ups. Never ask which car. Pump, receipt, and odometer photos are for this car. Use log_gas_fillup to save when requested.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Checking Marquise's fuel log…", invoked="Fuel logging context ready"
    ),
    structured_output=False,
)
async def get_fuel_logging_context() -> CallToolResult:
    started = await _start_tool("get_fuel_logging_context", limit=15)
    result = await fuel_logging_context()
    await _audit("get_fuel_logging_context", started)
    return _result(
        "Fuel photos are for Marquise, the Nissan. Read the photos and their capture time, then log the fill-up when requested.",
        result,
    )


@mcp.tool(
    title="Read fuel photo capture times",
    description="Read original EXIF capture dates and timezone offsets from attached pump, receipt, and odometer photos. The vision model cannot see EXIF. Pass original file attachments if available; images are discarded after metadata extraction. Missing metadata requires a visible receipt date or a short question. Never invent a capture time from upload time.",
    annotations=READ_ANNOTATIONS,
    meta={
        **_tool_meta(
            invoking="Reading photo capture times…", invoked="Photo timestamps checked"
        ),
        "openai/fileParams": ["photos"],
    },
    structured_output=False,
)
async def inspect_fuel_photos(photos: list[FuelPhoto]) -> CallToolResult:
    started = await _start_tool("inspect_fuel_photos", limit=10)
    result = await inspect_photos(photos)
    await _audit("inspect_fuel_photos", started, result_count=len(photos))
    return _result(
        "Original photo timestamps checked. Read the displayed pump and odometer numbers visually.",
        result,
    )


@mcp.tool(
    title="Log a gas fill-up for Marquise",
    description="Save one user-requested fill-up directly into Every Street's gas log for Marquise, the Nissan. Use readings from the user's odometer/pump/receipt photos, US gallons, miles, USD, and a supported date with explicit UTC offset. Never ask which car. Assume full tank unless told partial. At least total paid or price per gallon is required; the other is calculated. Conflicting arithmetic, impossible odometer progression, or implausible MPG are rejected. Retries return an existing matching fill-up without duplicating it. Call only when the owner asks to log the fill-up, and report the saved result.",
    annotations=WRITE_ANNOTATIONS,
    meta=_tool_meta(invoking="Saving Marquise's fill-up…", invoked="Fill-up saved"),
    structured_output=False,
)
async def log_gas_fillup(fillup: FuelFillupInput) -> CallToolResult:
    started = await _start_tool("log_gas_fillup", limit=5)
    result = await save_fuel_fillup(fillup)
    await _audit(
        "log_gas_fillup", started, action_type="log_gas_fillup", result_count=1
    )
    summary = (
        "This fill-up is already logged for Marquise; no duplicate was created."
        if result["already_logged"]
        else "The fill-up was saved to Marquise's Every Street gas log."
    )
    return _result(summary, result)


@mcp.tool(
    title="Get Every Street system health",
    description="Check database-backed app data and Bouncie live-webhook health without exposing credentials or logs.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Checking Every Street…", invoked="Health ready"),
    structured_output=False,
)
async def get_system_health() -> CallToolResult:
    started = await _start_tool("get_system_health")
    webhook = await TrackingService.get_webhook_status()
    latest_trip = (
        await Trip.find(
            {"source": "bouncie", "inactive": {"$ne": True}},
        )
        .sort(-Trip.endTime)
        .first_or_none()
    )
    report = await quality_report()
    result = {
        "ok": report["ok"],
        "service_available": True,
        "data_quality_warnings": report["warnings"],
        "as_of": datetime.now(UTC).isoformat(),
        "latest_historical_trip_end": (
            _json_default(latest_trip.endTime)
            if latest_trip and latest_trip.endTime
            else None
        ),
        "live_webhook": webhook,
        "mcp": {
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "authentication": "none",
        },
    }
    await _audit("get_system_health", started)
    return _result("Every Street system health is ready.", result)


@mcp.tool(
    title="Get coverage street segments",
    description="Read street segments, coverage status, length, first and last traversal, distinct trip counts and optional geometry. Use query_driving_data on segments for filtering or ranking by trip_count.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Reading streets…", invoked="Street segments ready"),
    structured_output=False,
)
async def get_coverage_streets(
    area_id: str,
    street_name: str | None = None,
    include_geometry: bool = False,
    offset: int = 0,
    limit: int = 10,
) -> CallToolResult:
    started = await _start_tool("get_coverage_streets")
    oid = PydanticObjectId(area_id)
    area = await CoverageArea.get(oid)
    if area is None:
        raise ValueError("Coverage area not found")
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("Use a nonnegative offset and a limit from 1 to 50")
    query = {"area_id": oid, "area_version": area.area_version}
    if street_name and street_name.strip():
        query["street_name"] = {
            "$regex": re.escape(street_name.strip()),
            "$options": "i",
        }
    streets = (
        await Street.find(query)
        .sort("segment_id")
        .skip(offset)
        .limit(limit + 1)
        .to_list()
    )
    page = streets[:limit]
    states = await CoverageState.find(
        {"area_id": oid, "segment_id": {"$in": [street.segment_id for street in page]}}
    ).to_list()
    by_segment = {state.segment_id: state for state in states}
    stats = await traversal_stats(
        oid, area.area_version, [street.segment_id for street in page]
    )
    rows = []
    for street in page:
        state = by_segment.get(street.segment_id)
        rows.append(
            {
                "segment_id": street.segment_id,
                "street_name": street.street_name,
                "highway_type": street.highway_type,
                "length_miles": street.length_miles,
                "status": state.status if state else "undriven",
                "first_driven_at": _json_default(state.first_driven_at)
                if state and state.first_driven_at
                else None,
                "last_driven_at": _json_default(state.last_driven_at)
                if state and state.last_driven_at
                else None,
                **stats.get(street.segment_id, NO_TRAVERSALS),
                "covered_length_miles": state.covered_length_miles if state else 0,
                "manually_marked": bool(state and state.manually_marked),
                **({"geometry": street.geometry} if include_geometry else {}),
            }
        )
    await _audit("get_coverage_streets", started, result_count=len(rows))
    return _result(
        f"Read {len(rows)} street segments.",
        {
            "area_id": area_id,
            "area_name": area.display_name,
            "area_version": area.area_version,
            "bounding_box": area.bounding_box,
            "streets": rows,
            "next_offset": offset + limit if len(streets) > limit else None,
        },
    )


async def _analytical_read(name, label, operation, *args):
    started = await _start_tool(name, limit=20)
    try:
        result = await operation(*args)
    except Exception:
        await _audit(name, started, outcome="error")
        raise
    await _audit(
        name, started, result_count=len(result["rows"]) if "rows" in result else None
    )
    return _result(label, result)


@mcp.tool(
    title="Get historical street coverage",
    description="Use area_id from list_coverage_areas. Get percentages and miles before and after a window, percentage-point gain, every credited trip, manual credits, new segment IDs and street names. Set end alone for coverage through that day. Use the same date for start and end for one day. Date-only bounds include both days, timestamp end is exclusive. Totals use the current network. Sort most_miles for the biggest drives. Filter by trip_id from find_trips.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Reading street history…", invoked="Coverage history ready"
    ),
    structured_output=False,
)
async def get_coverage_history(
    area_id: str,
    start: str | None = None,
    end: str | None = None,
    timezone: str = DEFAULT_ZONE,
    trip_id: str | None = None,
    include_repeats: bool = False,
    sort: Literal["latest", "most_miles"] = "latest",
    offset: int = 0,
    limit: int = 10,
) -> CallToolResult:
    return await _analytical_read(
        "get_coverage_history",
        "Street coverage history and changes.",
        history,
        area_id,
        start,
        end,
        timezone,
        trip_id,
        include_repeats,
        sort,
        offset,
        limit,
    )


@mcp.tool(
    title="Query historical driving data",
    description=(
        "Read-only analysis across full historical datasets, before paging. Start with limit=1 and no plan to see fields. "
        "Pass plan with filters (AND), any_of (OR), joins, group_by, metrics with aliases, having, sort and select. "
        "Example: trips, plan={group_by:['month'],metrics:[{op:'sum',field:'distance_miles',alias:'miles'}],sort:[{field:'miles',descending:true}]}. "
        "Join names prefix fields, e.g. trip.vehicle_id or route.duration_sec_avg. Join trip before route on credits, visits, traversals or region trips. "
        "Use area_id for segments (current), credits, traversals, estimated intersections or road_streaks. Use region_id for county_trips or city_trips. "
        "Dates filter trips, visits, fillups and area events. Calendar dates inclusive, timestamp end exclusive. "
        "Joining route adds excess_distance_miles and excess_duration_seconds relative to route medians. "
        "Straight-line distance is a geographic reference. Follow next_offset."
    ),
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Querying driving history…", invoked="Query ready"),
    structured_output=False,
)
async def query_driving_data(
    dataset: Dataset,
    plan: Query | None = None,
    area_id: str | None = None,
    region_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
    timezone: str = DEFAULT_ZONE,
    offset: int = 0,
    limit: int = 20,
) -> CallToolResult:
    return await _analytical_read(
        "query_driving_data",
        "Historical query results.",
        query_data,
        dataset,
        plan or Query(),
        area_id,
        region_id,
        start,
        end,
        timezone,
        offset,
        limit,
    )


@mcp.tool(
    title="Get visit and stop history",
    description="Find visits by arrival date, parked duration, local overnight stays, distinct days or frequently visited unnamed locations. Pair each arrival only to the next departure of that vehicle. Use group_by_site for rankings and site_id (saved place ID or returned unnamed site) for detail. Parking is inferred. Dates inclusive, timestamp end exclusive.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Pairing arrivals and departures…", invoked="Visits ready"
    ),
    structured_output=False,
)
async def get_visit_history(
    start: str | None = None,
    end: str | None = None,
    timezone: str = DEFAULT_ZONE,
    vehicle_id: str | None = None,
    site_id: str | None = None,
    unnamed_only: bool = False,
    paired_only: bool = False,
    overnight_only: bool = False,
    min_minutes: float | None = None,
    radius_meters: int = 100,
    group_by_site: bool = False,
    offset: int = 0,
    limit: int = 20,
) -> CallToolResult:
    return await _analytical_read(
        "get_visit_history",
        "Visit history and parking estimates.",
        visits,
        start,
        end,
        timezone,
        vehicle_id,
        site_id,
        unnamed_only,
        paired_only,
        overnight_only,
        min_minutes,
        radius_meters,
        group_by_site,
        offset,
        limit,
    )


@mcp.tool(
    title="Get vehicle, fill-up and calibrated odometer history",
    description="List vehicles and public IDs, page all fillups by vehicle, dates and odometer range, or use view=odometer for calibration history, a date or instant (at) and mileage milestone search. Date-only at means end of local day. Odometer defaults to Marquise. Corrections are estimates from measured fill-ups. No stored reading is changed.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Checking vehicle history…", invoked="Vehicle history ready"
    ),
    structured_output=False,
)
async def get_vehicle_history(
    view: Literal["vehicles", "fillups", "odometer"] = "vehicles",
    vehicle_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
    timezone: str = DEFAULT_ZONE,
    at: str | None = None,
    milestone_miles: float | None = None,
    min_odometer: float | None = None,
    max_odometer: float | None = None,
    offset: int = 0,
    limit: int = 20,
) -> CallToolResult:
    return await _analytical_read(
        "get_vehicle_history",
        "Vehicle history and readings.",
        vehicle_history,
        view,
        vehicle_id,
        start,
        end,
        timezone,
        at,
        milestone_miles,
        min_odometer,
        max_odometer,
        offset,
        limit,
    )


@mcp.tool(
    title="Explore individual cities and counties",
    description="List visited, unvisited, stopped or passed-through regions. For closest unvisited, supply latitude and longitude, status=unvisited, sort=nearest. Use region_id with view=trips for intersecting trip IDs and clipped miles or view=boundary for exact polygon vertex pages. List metrics reflect the last geographic sync.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(invoking="Exploring geography…", invoked="Region data ready"),
    structured_output=False,
)
async def explore_geography(
    level: Literal["county", "city"],
    region_id: str | None = None,
    search: str | None = None,
    state_fips: str | None = None,
    status: Literal[
        "all", "visited", "unvisited", "stopped", "passed_through"
    ] = "visited",
    sort: Literal["name", "nearest", "visit_count", "last_visit", "miles"] = "name",
    latitude: float | None = None,
    longitude: float | None = None,
    view: Literal["regions", "trips", "boundary"] = "regions",
    offset: int = 0,
    limit: int = 20,
) -> CallToolResult:
    return await _analytical_read(
        "explore_geography",
        "Geographic visit data.",
        explore,
        level,
        region_id,
        search,
        state_fips,
        status,
        sort,
        latitude,
        longitude,
        view,
        offset,
        limit,
    )


@mcp.tool(
    title="Check data quality and processing freshness",
    description="Check each scheduled processor's last success, missed runs, unassigned trip backlog, route builds, GPS observation availability, map matching errors, journal and geographic cache freshness. Use before assuming historical outputs are complete.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        invoking="Checking processing history…", invoked="Data quality ready"
    ),
    structured_output=False,
)
async def get_data_quality() -> CallToolResult:
    return await _analytical_read(
        "get_data_quality", "Processing freshness and data quality.", quality_report
    )


@mcp.tool(
    title="Prepare an Every Street action",
    description="Prepare a reversible goal or mission change for explicit review. This tool never commits the change.",
    annotations=READ_ANNOTATIONS,
    meta=_tool_meta(
        resource_uri=ACTION_RESOURCE_URI,
        invoking="Preparing action review…",
        invoked="Action ready for review",
    ),
    structured_output=False,
)
async def prepare_every_street_action(
    action: Literal[
        "save_coverage_goal",
        "create_coverage_mission",
        "start_coverage_mission",
        "finish_coverage_mission",
        "cancel_coverage_mission",
    ],
    arguments: dict[str, Any],
) -> CallToolResult:
    started = await _start_tool("prepare_every_street_action", limit=5)
    arguments = await _validate_action_arguments(action, arguments)
    nonce = uuid.uuid4().hex
    preview = {
        "action": action,
        "arguments": arguments,
        "expires_in_seconds": ACTION_MAX_AGE_SECONDS,
    }
    token = _action_serializer().dumps(
        {"action": action, "arguments": arguments, "nonce": nonce},
    )
    await _audit("prepare_every_street_action", started, action_type=action)
    return _result(
        "The action is prepared. Review it in the confirmation card; no data has changed.",
        {"prepared": True, "preview": preview},
        hidden={"action_token": token},
    )


@mcp.tool(
    title="Commit reviewed Every Street action",
    description="Commit the exact signed action selected in the Every Street review widget.",
    annotations=WRITE_ANNOTATIONS,
    meta=_tool_meta(
        visibility=["app"],
        invoking="Applying reviewed action…",
        invoked="Action applied",
    ),
    structured_output=False,
)
async def commit_every_street_action(action_token: str) -> CallToolResult:
    started = await _start_tool("commit_every_street_action", limit=5)
    payload = _load_action_token(action_token)
    action = str(payload["action"])
    arguments = await _validate_action_arguments(
        action,
        dict(payload.get("arguments") or {}),
    )
    await _consume_action_nonce(str(payload["nonce"]))
    if action == "save_coverage_goal":
        result = await CoverageIntelligenceService.save_goal(
            PydanticObjectId(str(arguments["area_id"])),
            target_percentage=float(arguments.get("target_percentage", 100.0)),
            target_date=_parse_target_date(arguments.get("target_date")),
            preferred_mission_minutes=int(
                arguments.get("preferred_mission_minutes", 90)
            ),
        )
    elif action == "create_coverage_mission":
        result = await CoverageIntelligenceService.create_mission(
            PydanticObjectId(str(arguments["area_id"])),
            segment_ids=list(arguments["segment_ids"]),
            expected_area_version=int(arguments["expected_area_version"]),
            expected_journal_revision=int(arguments["expected_journal_revision"]),
            requested_minutes=int(arguments.get("requested_minutes", 90)),
            start_lat=arguments.get("start_lat"),
            start_lon=arguments.get("start_lon"),
        )
    else:
        transition = action.removesuffix("_coverage_mission")
        result = await CoverageIntelligenceService.transition_mission(
            PydanticObjectId(str(arguments["mission_id"])),
            transition,
        )
    await _audit(
        "commit_every_street_action",
        started,
        action_type=action,
    )
    return _result(
        "The reviewed Every Street action was applied.",
        {"success": True, "result": result},
    )


def _widget_html(filename: str) -> str:
    return (Path(__file__).with_name(filename)).read_text(encoding="utf-8")


@mcp.resource(
    ACTION_RESOURCE_URI,
    name="Every Street Action Review",
    description="Review and explicitly commit a reversible Every Street action.",
    mime_type="text/html+skybridge",
    meta={
        "ui": {"prefersBorder": True, "domain": PUBLIC_APP_URL},
        "openai/widgetDomain": PUBLIC_APP_URL,
        "openai/widgetPrefersBorder": True,
        "openai/widgetDescription": "Review a reversible Every Street action before applying it.",
    },
)
def action_resource() -> str:
    return _widget_html("action_review.html")


_mcp_sdk_app = OpenAIMtlsProxyGuard(mcp.streamable_http_app())
mcp_http_app = _mcp_sdk_app
mcp_exact_app = ExactMcpPathAdapter(_mcp_sdk_app)


@asynccontextmanager
async def mcp_lifespan():
    """Run the SDK's streamable-HTTP session manager inside FastAPI lifespan."""

    async with mcp.session_manager.run():
        yield


__all__ = [
    "MODEL_TOOL_COUNT",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_COUNT",
    "mcp",
    "mcp_exact_app",
    "mcp_http_app",
    "mcp_lifespan",
]
