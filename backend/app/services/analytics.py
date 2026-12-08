"""Analytics foundation: collect provider metrics into append-only snapshots.

Rules:
- Only metrics a provider actually returned are stored as AVAILABLE with a value.
- A metric the provider did not return, or a failed call, is stored as UNAVAILABLE with a reason.
  It is never stored as zero, and it is never displayed as a number.
- Each collection appends rows. Previous snapshots are never changed, so history is preserved.
- Only metrics listed in SUPPORTED_METRICS are collected. Engagement metrics stay out until a
  verified official source exists for them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, PlatformNotAvailable, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, Platform, Role
from app.integrations.base import ProviderError
from app.integrations.registry import get_connector
from app.models import MetricSnapshot, SocialAccount
from app.models.base import new_id
from app.security.vault import get_vault
from app.services.accounts import active_token, get_owned_account
from app.services.audit import record
from app.services.workspaces import require_member

AVAILABLE = "AVAILABLE"
UNAVAILABLE = "UNAVAILABLE"
NOT_RETURNED = "NOT_RETURNED_BY_PROVIDER"


@dataclass(frozen=True)
class MetricSpec:
    name: str  # our metric name
    provider_field: str  # the field the provider returns
    source_endpoint: str


# Facebook Page counts. Field names come from the Page object in the Graph API. Not verified live.
SUPPORTED_METRICS: dict[str, tuple[MetricSpec, ...]] = {
    "FACEBOOK": (
        MetricSpec("followers", "followers_count", "GET /{page-id}?fields=followers_count,fan_count"),
        MetricSpec("page_likes", "fan_count", "GET /{page-id}?fields=followers_count,fan_count"),
    ),
}


def collect_account_metrics(
    db: Session, *, user_id: str, workspace_id: str, account_id: str, now: datetime | None = None
) -> list[MetricSnapshot]:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.ALL)
    account = get_owned_account(db, user_id=user_id, workspace_id=workspace_id, account_id=account_id)
    if account.status == AccountStatus.DISCONNECTED:
        raise Conflict("This account is disconnected. Reconnect it to collect metrics.", code="ACCOUNT_NOT_CONNECTED")

    specs = SUPPORTED_METRICS.get(account.platform)
    if not specs:
        raise Unprocessable(f"Metrics for {account.platform} are not available yet.", code="METRICS_NOT_AVAILABLE")
    connector = get_connector(account.platform)
    if connector is None or not connector.supports("get_insights"):
        raise PlatformNotAvailable(f"{account.platform} metrics are not connected to the official API yet.")

    token = active_token(db, account.id)
    if token is None:
        return _write(db, account, specs, now, values={}, reason="NO_ACTIVE_TOKEN", user_id=user_id)

    try:
        data = connector.get_insights(
            get_vault().decrypt(token.access_token_ct, context=f"oauth_token:{token.id}:access"),
            account.provider_account_id,
        )
    except ProviderError as exc:
        return _write(db, account, specs, now, values={}, reason=exc.code, user_id=user_id)
    return _write(db, account, specs, now, values=data, reason=None, user_id=user_id)


def _write(
    db: Session,
    account: SocialAccount,
    specs: tuple[MetricSpec, ...],
    now: datetime,
    *,
    values: dict[str, object],
    reason: str | None,
    user_id: str,
) -> list[MetricSnapshot]:
    rows: list[MetricSnapshot] = []
    for spec in specs:
        value = values.get(spec.provider_field)
        if reason is None and isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            availability, metric_value, why = AVAILABLE, value, None
        else:
            availability, metric_value, why = UNAVAILABLE, None, reason or NOT_RETURNED
        row = MetricSnapshot(
            id=new_id(),
            workspace_id=account.workspace_id,
            social_account_id=account.id,
            provider=account.platform,
            provider_account_id=account.provider_account_id,
            provider_post_id=None,
            metric_name=spec.name,
            metric_value=metric_value,
            availability=availability,
            unavailable_reason=why,
            source_endpoint=spec.source_endpoint,
            collected_at=now,
        )
        db.add(row)
        rows.append(row)
    db.flush()
    record(
        db,
        workspace_id=account.workspace_id,
        actor_user_id=user_id,
        action="metrics.collected",
        entity_type="social_account",
        entity_id=account.id,
        metadata={
            "platform": account.platform,
            "available": sum(1 for r in rows if r.availability == AVAILABLE),
            "unavailable": sum(1 for r in rows if r.availability == UNAVAILABLE),
            "reason": reason,
        },
    )
    db.commit()
    return rows


def list_snapshots(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    account_id: str | None = None,
    metric: str | None = None,
    limit: int = 200,
) -> list[MetricSnapshot]:
    require_member(db, user_id, workspace_id, Role.ALL)
    stmt = select(MetricSnapshot).where(MetricSnapshot.workspace_id == workspace_id)
    if account_id:
        stmt = stmt.where(MetricSnapshot.social_account_id == account_id)
    if metric:
        stmt = stmt.where(MetricSnapshot.metric_name == metric)
    stmt = stmt.order_by(MetricSnapshot.collected_at.desc(), MetricSnapshot.id.desc()).limit(min(max(limit, 1), 500))
    return list(db.scalars(stmt))


# --- status view -----------------------------------------------------------------------------
# Honest per-platform status for the analytics page. It reports what is wired, never a number.
NOT_IMPLEMENTED_STATE = "NOT_IMPLEMENTED"
NO_CONNECTED_ACCOUNT_STATE = "NO_CONNECTED_ACCOUNT"
NOT_COLLECTED_STATE = "NOT_COLLECTED"
COLLECTED_STATE = "COLLECTED"


def analytics_status(db: Session, *, user_id: str, workspace_id: str) -> list[dict[str, object]]:
    require_member(db, user_id, workspace_id, Role.ALL)
    rows: list[dict[str, object]] = []
    for platform in Platform.ALL:
        metrics = SUPPORTED_METRICS.get(platform, ())
        connected = db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .where(
                SocialAccount.workspace_id == workspace_id,
                SocialAccount.platform == platform,
                SocialAccount.status != AccountStatus.DISCONNECTED,
            )
        )
        latest = db.scalar(
            select(func.max(MetricSnapshot.collected_at)).where(
                MetricSnapshot.workspace_id == workspace_id, MetricSnapshot.provider == platform
            )
        )
        if not metrics:
            state = NOT_IMPLEMENTED_STATE
        elif not connected:
            state = NO_CONNECTED_ACCOUNT_STATE
        elif latest is None:
            state = NOT_COLLECTED_STATE
        else:
            state = COLLECTED_STATE
        rows.append(
            {
                "platform": platform,
                "state": state,
                "metrics": [m.name for m in metrics],
                "connected_accounts": int(connected or 0),
                "latest_collected_at": latest.isoformat() if latest is not None else None,
            }
        )
    return rows
