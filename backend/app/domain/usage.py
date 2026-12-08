"""Usage limits: parsing of the configured limits. Pure logic, no database and no settings access.

No plan is hardcoded here. The owner sets limits through USAGE_LIMITS (a JSON object). With no value set,
no limit applies and the API reports every limit as "not configured" (null), never as zero.
"""

from __future__ import annotations

import json
from datetime import datetime

POSTS_PER_MONTH = "posts_per_month"
CONNECTED_ACCOUNTS = "connected_accounts"
UPLOADS_PER_MONTH = "uploads_per_month"

ALLOWED_METRICS = (POSTS_PER_MONTH, CONNECTED_ACCOUNTS, UPLOADS_PER_MONTH)
MONTHLY_METRICS = frozenset({POSTS_PER_MONTH, UPLOADS_PER_MONTH})


def parse_usage_limits(raw: str) -> dict[str, int]:
    """Parse USAGE_LIMITS. Empty means no limits. Unknown keys, non-integers, and values below 1 are errors."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("USAGE_LIMITS must be a JSON object.") from exc
    if not isinstance(data, dict):
        raise ValueError("USAGE_LIMITS must be a JSON object.")
    out: dict[str, int] = {}
    for key, value in data.items():
        if key not in ALLOWED_METRICS:
            raise ValueError(f"USAGE_LIMITS has an unknown limit: {key}.")
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"USAGE_LIMITS value for {key} must be a whole number of at least 1.")
        out[key] = value
    return out


def month_start(now: datetime) -> datetime:
    """Start of the current calendar month in UTC. Monthly limits reset at this boundary."""
    utc = now.astimezone(now.tzinfo) if now.tzinfo else now
    return utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
