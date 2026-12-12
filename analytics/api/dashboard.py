"""API routes for dashboard analytics and insights."""

import logging

from fastapi import APIRouter, HTTPException, Request, status

from analytics.services.dashboard_service import DashboardService
from analytics.services.insight_query import insight_query
from analytics.services.mobility_insights_service import MobilityInsightsService
from core.cache import cached
from core.trip_query_spec import TripQuerySpec

logger = logging.getLogger(__name__)
router = APIRouter()


@cached("movement_insights", ttl_seconds=300)
async def _movement_insights_cached(query: dict):
    return await MobilityInsightsService.get_mobility_insights(query)


@router.get("/api/movement-insights")
async def get_movement_insights(request: Request):
    query = insight_query(
        TripQuerySpec.from_request(request).to_mongo_query(enforce_source=True)
    )
    if request.query_params.get("refresh") == "true":
        return await MobilityInsightsService.get_mobility_insights(query)
    return await _movement_insights_cached(query)


@cached("driving_insights", ttl_seconds=300)
async def _driving_insights_cached(query: dict, include_movement: bool = True):
    return await DashboardService.get_driving_insights(
        query,
        include_movement=include_movement,
    )


@cached("metrics", ttl_seconds=300)
async def _metrics_cached(query: dict):
    return await DashboardService.get_metrics(query)


@router.get("/api/driving-insights")
async def get_driving_insights(request: Request):
    """Get aggregated driving insights."""
    spec = TripQuerySpec.from_request(request)
    include_patterns = request.query_params.get("include_patterns") == "true"
    start, end = spec.resolve_date_window()
    if include_patterns and (not start or not end or start > end):
        raise HTTPException(status_code=400, detail="Invalid date range")
    try:
        include_movement = str(
            request.query_params.get("include_movement", "true")
        ).lower() not in {"0", "false", "no", "off"}
        if include_patterns:
            # The interactive recap and its trip lists must both reflect current
            # history, even immediately after an edit, import or manual refresh.
            return await DashboardService.get_driving_insights(
                spec.to_mongo_query(),
                include_movement=include_movement,
                include_patterns=True,
                day_log=start == end,
            )
        query = spec.to_mongo_query()
        return await _driving_insights_cached(query, include_movement)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error in get_driving_insights")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )


@router.get("/api/metrics")
async def get_metrics(request: Request):
    """Get trip metrics and statistics using database aggregation."""
    try:
        query = TripQuerySpec.from_request(
            request,
            include_invalid=True,
        ).to_mongo_query(enforce_source=True)
        query["invalid"] = {"$ne": True}
        return await _metrics_cached(query)
    except Exception as e:
        logger.exception("Error in get_metrics")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )
