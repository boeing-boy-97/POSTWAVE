"""Usage limits and analytics status tests.

MOCK TESTS. No provider is contacted. Limits come from a test-only settings stub. Real plan values are owner-set
through USAGE_LIMITS and are not hardcoded anywhere.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.core.time import utcnow
from app.domain.enums import AccountStatus
from app.domain.usage import (
    CONNECTED_ACCOUNTS,
    POSTS_PER_MONTH,
    UPLOADS_PER_MONTH,
    month_start,
    parse_usage_limits,
)
from app.integrations.registry import override_connectors
from app.integrations.threads.connector import ThreadsConnector
from app.models import MetricSnapshot, SocialAccount
from app.models.base import new_id
from app.services import accounts, analytics, content, usage
from app.services.auth import signup
from tests.fakes import owned_media

APP_ID = "1001"
APP_SECRET = "threads-test-secret-not-real"


def _set_limits(monkeypatch, raw: str) -> None:
    monkeypatch.setattr("app.services.usage.get_settings", lambda: SimpleNamespace(usage_limits=raw))


@pytest.fixture()
def team(db):
    user, ws = signup(db, email="usage@example.com", password="long-enough-pw", name="U", workspace_name="Usage WS")
    db.commit()
    return user, ws


def _account(db, ws, owner_id, platform="FACEBOOK", status=AccountStatus.CONNECTED) -> SocialAccount:
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform=platform,
        provider_account_id=f"pid-{new_id()[:8]}",
        display_name="Brand",
        handle="@brand",
        scopes="publish",
        status=status,
        connected_at=utcnow(),
        owner_user_id=owner_id,
    )
    db.add(account)
    db.commit()
    return account


# --- parsing (pure) ----------------------------------------------------------------------------
def test_empty_limits_mean_no_limit_configured():
    assert parse_usage_limits("") == {}
    assert parse_usage_limits("   ") == {}


def test_valid_limits_parse_to_integers():
    assert parse_usage_limits('{"posts_per_month": 500, "connected_accounts": 10}') == {
        "posts_per_month": 500,
        "connected_accounts": 10,
    }


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"plan_name": 1}',
        '{"posts_per_month": 0}',
        '{"posts_per_month": -5}',
        '{"posts_per_month": "100"}',
        '{"posts_per_month": true}',
        '{"posts_per_month": 1.5}',
    ],
)
def test_invalid_limits_are_refused(raw):
    with pytest.raises(ValueError):
        parse_usage_limits(raw)


def test_settings_refuse_invalid_usage_limits_at_startup():
    from app.core.config import Settings

    with pytest.raises(ValueError):
        Settings(database_url="postgresql+psycopg://x@/y", jwt_secret="x", usage_limits='{"nope": 1}')


def test_month_start_is_the_first_of_the_utc_month():
    now = datetime(2026, 12, 17, 15, 30, tzinfo=UTC)
    assert month_start(now) == datetime(2026, 12, 1, tzinfo=UTC)


# --- counts and enforcement --------------------------------------------------------------------
def test_with_no_limits_nothing_is_refused_and_every_limit_reports_null(db, team, monkeypatch):
    _set_limits(monkeypatch, "")
    user, ws = team
    view = usage.usage_view(db, user_id=user.id, workspace_id=ws.id)
    assert view["configured"] is False
    assert all(m["limit"] is None for m in view["metrics"])
    usage.enforce(db, workspace_id=ws.id, metric=POSTS_PER_MONTH)  # does not raise


def test_post_limit_refuses_the_next_create_with_a_stable_code(db, team, monkeypatch):
    _set_limits(monkeypatch, '{"posts_per_month": 2}')
    user, ws = team
    account = _account(db, ws, user.id)
    content.create_post(db, user_id=user.id, workspace_id=ws.id, body="one", account_ids=[account.id], timezone="UTC")
    content.create_post(db, user_id=user.id, workspace_id=ws.id, body="two", account_ids=[account.id], timezone="UTC")
    with pytest.raises(AppError) as raised:
        content.create_post(
            db, user_id=user.id, workspace_id=ws.id, body="three", account_ids=[account.id], timezone="UTC"
        )
    assert raised.value.code == "USAGE_LIMIT_REACHED"
    assert raised.value.status_code == 402
    assert raised.value.details == {"metric": POSTS_PER_MONTH, "limit": 2, "used": 2}


def test_editing_does_not_count_against_the_post_limit(db, team, monkeypatch):
    _set_limits(monkeypatch, '{"posts_per_month": 1}')
    user, ws = team
    account = _account(db, ws, user.id)
    post = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body="one", account_ids=[account.id], timezone="UTC"
    )
    content.edit_post(
        db, user_id=user.id, workspace_id=ws.id, post_id=post.id, body="one, edited", account_ids=[account.id]
    )  # no raise


def test_a_new_month_resets_the_monthly_count(db, team, monkeypatch):
    _set_limits(monkeypatch, '{"uploads_per_month": 1}')
    user, ws = team
    owned_media(db, user_id=user.id, workspace_id=ws.id)
    with pytest.raises(AppError):
        usage.enforce(db, workspace_id=ws.id, metric=UPLOADS_PER_MONTH)
    next_month = datetime(2099, 1, 15, tzinfo=UTC)
    usage.enforce(db, workspace_id=ws.id, metric=UPLOADS_PER_MONTH, now=next_month)  # counts restart


def test_connected_account_limit_ignores_disconnected_accounts(db, team, monkeypatch):
    _set_limits(monkeypatch, '{"connected_accounts": 1}')
    user, ws = team
    _account(db, ws, user.id)
    _account(db, ws, user.id, status=AccountStatus.DISCONNECTED)
    view = usage.usage_view(db, user_id=user.id, workspace_id=ws.id)
    connected = next(m for m in view["metrics"] if m["metric"] == CONNECTED_ACCOUNTS)
    assert connected["used"] == 1
    with pytest.raises(AppError) as raised:
        usage.enforce(db, workspace_id=ws.id, metric=CONNECTED_ACCOUNTS)
    assert raised.value.code == "USAGE_LIMIT_REACHED"


def test_starting_a_connection_is_refused_at_the_account_limit(db, team, monkeypatch):
    _set_limits(monkeypatch, '{"connected_accounts": 1}')
    user, ws = team
    _account(db, ws, user.id, platform="THREADS")
    connector = ThreadsConnector(app_id=APP_ID, app_secret=APP_SECRET)
    with override_connectors(connector):
        with pytest.raises(AppError) as raised:
            accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="THREADS")
    assert raised.value.code == "USAGE_LIMIT_REACHED"


def test_usage_view_is_refused_to_non_members(db, team, monkeypatch):
    _set_limits(monkeypatch, "")
    _user, ws = team
    other, _ = signup(db, email="outsider@example.com", password="long-enough-pw", name="O", workspace_name="Other")
    db.commit()
    with pytest.raises(AppError):
        usage.usage_view(db, user_id=other.id, workspace_id=ws.id)


# --- analytics status ----------------------------------------------------------------------------
def _status(rows, platform):
    return next(r for r in rows if r["platform"] == platform)


def test_analytics_status_is_honest_per_platform(db, team):
    user, ws = team
    rows = analytics.analytics_status(db, user_id=user.id, workspace_id=ws.id)
    assert _status(rows, "INSTAGRAM")["state"] == "NOT_IMPLEMENTED"  # no metric source wired
    assert _status(rows, "FACEBOOK")["state"] == "NO_CONNECTED_ACCOUNT"

    account = _account(db, ws, user.id)
    rows = analytics.analytics_status(db, user_id=user.id, workspace_id=ws.id)
    assert _status(rows, "FACEBOOK")["state"] == "NOT_COLLECTED"
    assert _status(rows, "FACEBOOK")["connected_accounts"] == 1
    assert _status(rows, "FACEBOOK")["latest_collected_at"] is None

    db.add(
        MetricSnapshot(
            id=new_id(),
            workspace_id=ws.id,
            social_account_id=account.id,
            provider="FACEBOOK",
            provider_account_id=account.provider_account_id,
            metric_name="followers",
            metric_value=42,
            availability="AVAILABLE",
            source_endpoint="GET /{page-id}?fields=followers_count",
            collected_at=utcnow(),
        )
    )
    db.commit()
    rows = analytics.analytics_status(db, user_id=user.id, workspace_id=ws.id)
    assert _status(rows, "FACEBOOK")["state"] == "COLLECTED"
    assert _status(rows, "FACEBOOK")["latest_collected_at"] is not None
