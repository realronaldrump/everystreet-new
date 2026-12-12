"""ARQ task for building recurring route templates from stored trips."""

from __future__ import annotations

import uuid
from typing import Any

from core.redis import get_shared_redis
from db.models import TaskHistory, Trip
from recurring_routes.models import (
    ROUTE_BUILD_TIMEOUT_SECONDS,
    BuildRecurringRoutesRequest,
)
from recurring_routes.services.builder import RecurringRoutesBuilder
from tasks.ops import run_task_with_history


async def build_recurring_routes(
    ctx: dict[str, Any],
    build_request: dict[str, Any] | None = None,
    manual_run: bool = False,
) -> dict[str, Any]:
    """Execute a queued recurring routes build job."""
    job_id = None
    if isinstance(ctx, dict):
        job_id = ctx.get("job_id") or ctx.get("id")
    if not job_id:
        job_id = str(uuid.uuid4())
        if isinstance(ctx, dict):
            ctx["job_id"] = job_id

    request = BuildRecurringRoutesRequest(**(build_request or {}))
    builder = RecurringRoutesBuilder()

    redis = await get_shared_redis()
    lock = redis.lock(
        "locks:recurring_routes", timeout=ROUTE_BUILD_TIMEOUT_SECONDS + 60
    )
    if not await lock.acquire(blocking=False):
        return {"status": "skipped", "reason": "build_in_progress"}
    try:
        return await run_task_with_history(
            ctx,
            "build_recurring_routes",
            lambda: builder.run(job_id, request),
            manual_run=manual_run,
        )
    finally:
        await lock.release()


async def refresh_recurring_routes(ctx: dict[str, Any]) -> dict[str, Any]:
    """Use the start of a completed build so imports during it stay eligible."""
    previous = await TaskHistory.get_pymongo_collection().find_one(
        {
            "task_id": "build_recurring_routes",
            "status": "COMPLETED",
            "result.status": "success",
            "start_time": {"$type": "date"},
        },
        {"start_time": 1},
        sort=[("timestamp", -1)],
    )
    if previous:
        changed = await Trip.get_pymongo_collection().find_one(
            {
                "source": "bouncie",
                "$or": [
                    {field: {"$gte": previous["start_time"]}}
                    for field in (
                        "saved_at",
                        "matched_at",
                        "geocoded_at",
                        "inactive_at",
                        "startTime",
                    )
                ],
            },
            {"_id": 1},
        )
        if not changed:

            async def unchanged():
                return {"status": "unchanged"}

            return await run_task_with_history(ctx, "build_recurring_routes", unchanged)
    return await build_recurring_routes(ctx)
