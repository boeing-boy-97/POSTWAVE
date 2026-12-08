"""Time helpers. All persisted timestamps are timezone-aware UTC."""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.errors import Unprocessable


def utcnow() -> datetime:
    return datetime.now(UTC)


def require_aware_utc(value: datetime, field: str = "datetime") -> datetime:
    """Reject naive datetimes; convert aware ones to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise Unprocessable(f"{field} must include a timezone offset, for example 2026-12-10T09:00:00+05:30.")
    return value.astimezone(UTC)
