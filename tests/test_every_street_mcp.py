from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from db_helpers import init_mock_beanie
from httpx import ASGITransport, AsyncClient

from app import app
from db.models import McpAuditEvent
from every_street_mcp.api import get_chatgpt_status
from every_street_mcp.security import OpenAIMtlsProxyGuard
from every_street_mcp.server import (
    ACTION_RESOURCE_URI,
    MODEL_TOOL_COUNT,
    TOOL_COUNT,
    mcp,
    mcp_lifespan,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def mcp_db():
    return await init_mock_beanie(McpAuditEvent, database_name="test_mcp_db")


async def test_mcp_catalog_is_anonymous_and_contains_expected_tools() -> None:
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    expected = {
        "get_every_street_snapshot",
        "analyze_driving_history",
        "find_trips",
        "get_trip_details",
        "analyze_places",
        "analyze_recurring_routes",
        "get_geographic_coverage",
        "list_coverage_areas",
        "get_coverage_intelligence",
        "recommend_coverage_missions",
        "get_live_drive",
        "get_vehicle_economics",
        "get_fuel_logging_context",
        "inspect_fuel_photos",
        "log_gas_fillup",
        "get_system_health",
        "get_data_quality",
        "get_visit_history",
        "get_vehicle_history",
        "query_driving_data",
        "get_coverage_history",
        "explore_geography",
        "get_coverage_streets",
        "prepare_every_street_action",
        "commit_every_street_action",
    }
    assert expected <= set(tools)
    assert len(tools) == TOOL_COUNT
    assert sum(tool.meta["ui"]["visibility"] != ["app"] for tool in tools.values()) == (
        MODEL_TOOL_COUNT
    )
    for tool in tools.values():
        assert tool.meta["securitySchemes"] == [{"type": "noauth"}]


async def test_only_reviewed_commit_is_hidden_from_model() -> None:
    tools = {tool.name: tool for tool in await mcp.list_tools()}

    assert tools["commit_every_street_action"].meta["ui"]["visibility"] == ["app"]
    assert tools["prepare_every_street_action"].annotations.readOnlyHint is True
    assert tools["commit_every_street_action"].annotations.readOnlyHint is False
    assert tools["commit_every_street_action"].annotations.destructiveHint is False
    assert tools["log_gas_fillup"].meta["ui"]["visibility"] == ["model", "app"]
    assert tools["log_gas_fillup"].annotations.readOnlyHint is False
    assert tools["log_gas_fillup"].annotations.idempotentHint is True
    assert tools["inspect_fuel_photos"].meta["openai/fileParams"] == ["photos"]


async def test_photo_file_schema_matches_openai_contract() -> None:
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    schema = tools["inspect_fuel_photos"].inputSchema
    file_schema = schema["$defs"]["FuelPhoto"]
    assert {"file_id", "download_url", "mime_type", "file_name"} <= set(
        file_schema["properties"]
    )
    assert set(file_schema["required"]) == {"file_id", "download_url"}


async def test_mcp_registers_versioned_app_resources() -> None:
    resources = {str(resource.uri): resource for resource in await mcp.list_resources()}

    assert set(resources) == {ACTION_RESOURCE_URI}
    tools = await mcp.list_tools()
    for tool in tools:
        if tool.name == "prepare_every_street_action":
            assert tool.meta["ui"]["resourceUri"] == ACTION_RESOURCE_URI
        else:
            assert "resourceUri" not in tool.meta["ui"]
            assert "openai/outputTemplate" not in tool.meta


async def test_fastapi_mount_serves_anonymous_mcp_initialize() -> None:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "every-street-test", "version": "1.0"},
        },
    }
    async with (
        mcp_lifespan(),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://www.everystreet.me",
        ) as client,
    ):
        response = await client.post(
            "/mcp",
            json=request,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["result"]["serverInfo"]["name"] == "every-street-intelligence"


async def test_optional_mtls_guard_requires_trusted_proxy_assertion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def downstream(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 204,
                "headers": [],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    monkeypatch.setenv("EVERYSTREET_MCP_REQUIRE_MTLS", "true")
    guarded = OpenAIMtlsProxyGuard(downstream)
    async with AsyncClient(
        transport=ASGITransport(app=guarded),
        base_url="https://www.everystreet.me",
    ) as client:
        rejected = await client.get("/")
        accepted = await client.get(
            "/",
            headers={"cf-tls-client-auth-cert-verified": "SUCCESS"},
        )

    assert rejected.status_code == 403
    assert accepted.status_code == 204


async def test_owner_status_reports_redacted_mcp_activity(mcp_db) -> None:
    now = datetime.now(UTC)
    await McpAuditEvent(
        request_id="request-1",
        subject_hash="anonymous-hash",
        tool_name="get_every_street_snapshot",
        outcome="success",
        duration_ms=12,
        created_at=now,
        expires_at=now + timedelta(days=30),
    ).insert()

    status = await get_chatgpt_status()

    assert status["authentication"] == "none"
    assert status["activity_24h"] == {"calls": 1, "errors": 0}
    assert status["latest_call"]["tool"] == "get_every_street_snapshot"
    assert "subject_hash" not in status["latest_call"]


@pytest.fixture
async def trip_tools(monkeypatch):
    from unittest.mock import AsyncMock

    from db.models import Place, Trip, Vehicle
    from every_street_mcp import server

    await init_mock_beanie(Trip, Place, Vehicle, database_name="test_mcp_trip_reads")
    monkeypatch.setattr(server, "_start_tool", AsyncMock(return_value=0))
    monkeypatch.setattr(server, "_audit", AsyncMock())
    return Trip.get_pymongo_collection()


async def test_trip_track_pages_preserve_precision_duplicates_and_parts(trip_tools):
    first = [-100.123456789, 34.00000001]
    last = [-99.8, 34.2]
    now = datetime(2026, 1, 1, tzinfo=UTC)
    inserted = await trip_tools.insert_one(
        {
            "transactionId": "example",
            "startTime": now,
            "endTime": now + timedelta(minutes=2),
            "gps": {"type": "LineString", "coordinates": [first, first, last]},
            "matchedGps": {
                "type": "MultiLineString",
                "coordinates": [[first, first], [last, last]],
            },
            "coordinates": [
                {"lat": first[1], "lon": first[0], "timestamp": now, "speed": 0}
            ],
            "startOdometer": 100,
            "endOdometer": 101,
            "hardBrakingCounts": 0,
            "vin": "not-for-trip-results",
            "coverage_lease_token": "private",
        }
    )
    from every_street_mcp.server import get_trip_details

    result = await get_trip_details("example", limit=2)
    body = result.structuredContent
    assert not result.meta
    assert body["point_counts"] == {"raw": 3, "matched": 4, "display": 0, "samples": 1}
    assert body["track"]["segments"][0]["coordinates"] == [first, first]
    assert body["track"]["next_offset"] == 2
    assert body["trip"]["start_point"]["coordinates"] == first
    assert body["trip"]["end_point"]["coordinates"] == last
    assert body["trip"]["start_odometer_miles"] == 100
    assert body["trip"]["duration_seconds"] == 120
    assert "vin" not in body["trip"]
    assert "coverage_lease_token" not in body["trip"]
    page = (
        await get_trip_details(str(inserted.inserted_id), "matched", 1, 2)
    ).structuredContent["track"]
    assert page["segments"] == [
        {"segment_index": 0, "offset_in_segment": 1, "coordinates": [first]},
        {"segment_index": 1, "offset_in_segment": 0, "coordinates": [last]},
    ]
    page = (await get_trip_details("example", "raw", 2, 2)).structuredContent["track"]
    assert page["segments"][0]["coordinates"] == [last]
    assert page["next_offset"] is None
    page = (await get_trip_details("example", "samples")).structuredContent["track"]
    assert page["samples"] == [
        {
            "longitude": first[0],
            "latitude": first[1],
            "timestamp": "2026-01-01T00:00:00Z",
            "speed_mph": 0,
        }
    ]
    page = (await get_trip_details("example", "display")).structuredContent["track"]
    assert page["segments"] == []
    assert page["next_offset"] is None
    with pytest.raises(ValueError, match="limit"):
        await get_trip_details("example", limit=251)
    with pytest.raises(ValueError, match="not found"):
        await get_trip_details("unknown")


async def test_find_trips_filters_summaries_and_pages(trip_tools):
    from every_street_mcp.server import find_trips

    for i in range(4):
        await trip_tools.insert_one(
            {
                "transactionId": f"trip-{i}",
                "source": "bouncie",
                "startTime": datetime(2026, 1, 1, tzinfo=UTC),
                "startLocation": {"formatted_address": "1 First St."},
                "destinationPlaceName": "School [east]",
                "invalid": i == 3,
            }
        )
    args = {
        "preset": "all_time",
        "destination": "[east]",
        "origin": "first st.",
        "limit": 2,
    }
    first = (await find_trips(**args)).structuredContent
    assert first["has_more"]
    assert first["next_offset"] == 2
    assert [trip["transaction_id"] for trip in first["trips"]] == ["trip-2", "trip-1"]
    second = (await find_trips(**args, offset=2)).structuredContent
    assert [trip["transaction_id"] for trip in second["trips"]] == ["trip-0"]
    assert second["next_offset"] is None
    assert not (
        await find_trips(preset="all_time", destination=".*")
    ).structuredContent["trips"]


async def test_nearby_search_uses_selected_index_and_radius(trip_tools, monkeypatch):
    from unittest.mock import AsyncMock

    from every_street_mcp import server
    from every_street_mcp.trip_data import TripProximity

    mock_query = AsyncMock(return_value=[])
    monkeypatch.setattr(server, "aggregate_to_list", mock_query)
    for target, field in (
        ("route", "gps"),
        ("start", "startGeoPoint"),
        ("end", "destinationGeoPoint"),
    ):
        near = TripProximity(
            longitude=-100, latitude=40, radius_meters=100, target=target
        )
        await server.find_trips(near=near)
        query = mock_query.call_args.args[1][0]["$geoNear"]
        assert query["near"] == {"type": "Point", "coordinates": [-100, 40]}
        assert query["key"] == field
        assert query["maxDistance"] == 100
        assert query["query"]["source"] == "bouncie"


async def test_live_page_uses_latest_sample_independently_of_offset(
    trip_tools, monkeypatch
):
    from unittest.mock import AsyncMock

    from every_street_mcp import server

    monkeypatch.setattr(
        server.live_tracking, "is_enabled", AsyncMock(return_value=True)
    )
    live = {
        "coordinates": [{"lat": 40, "lon": -100}, {"lat": 41, "lon": -101, "speed": 0}]
    }
    monkeypatch.setattr(
        server.TrackingService, "get_active_trip", AsyncMock(return_value=live)
    )
    body = (await server.get_live_drive(limit=1)).structuredContent
    assert body["ephemeral"]
    assert body["track"]["next_offset"] == 1
    assert body["track"]["samples"][0]["timestamp"] is None
    assert body["latest_sample"]["latitude"] == 41
    assert body["latest_sample"]["speed_mph"] == 0
