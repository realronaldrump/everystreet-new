"""Calendar boundaries shared by all historical MCP reads."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_ZONE = "America/Denver"
HISTORY = {"source": "bouncie", "inactive": {"$ne": True}, "invalid": {"$ne": True}}


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Use an IANA timezone such as America/Denver") from exc


def boundary(value: str | datetime, timezone: str, *, end=False) -> datetime:
    """Include the entire end date. Explicit instants are exclusive upper bounds."""
    local = zone(timezone)
    if isinstance(value, datetime):
        instant = value
    elif len(value) == 10:
        day = date.fromisoformat(value) + timedelta(days=int(end))
        instant = datetime.combine(day, time.min)
    else:
        instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=local)
        if instant.astimezone(UTC).astimezone(local) != instant:
            raise ValueError(
                "Nonexistent local time. Supply a timestamp with an offset."
            )
    return instant.astimezone(UTC)


def bounds(start, end, timezone=DEFAULT_ZONE):
    zone(timezone)
    low = boundary(start, timezone) if start is not None else None
    high = boundary(end, timezone, end=True) if end is not None else None
    if low and high and low >= high:
        raise ValueError("Start must precede the exclusive end")
    return low, high


def window_info(low, high, timezone):
    return {
        "start": low.isoformat() if low else None,
        "end": high.isoformat() if high else None,
        "end_exclusive": True,
        "timezone": timezone,
    }


def date_filter(low, high):
    return {**({"$gte": low} if low else {}), **({"$lt": high} if high else {})}


def date_query(preset, start, end, timezone=DEFAULT_ZONE):
    local = zone(timezone)
    now = datetime.now(UTC)
    if start is not None or end is not None or preset == "custom":
        if start is None and end is None:
            raise ValueError("Custom windows require a start or end")
        low, high = bounds(start, end, timezone)
    elif preset == "all_time":
        low = high = None
    elif preset == "year_to_date":
        low = datetime(now.astimezone(local).year, 1, 1, tzinfo=local).astimezone(UTC)
        high = now
    else:
        days = {"last_7_days": 7, "last_30_days": 30, "last_90_days": 90}[preset]
        first = now.astimezone(local).date() - timedelta(days=days - 1)
        low = datetime.combine(first, time.min, local).astimezone(UTC)
        high = now
    query = dict(HISTORY)
    if low or high:
        query["startTime"] = date_filter(low, high)
    return query, low, high
