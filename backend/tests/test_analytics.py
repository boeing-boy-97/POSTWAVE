"""Analytics foundation: provider-sourced snapshots. Meta is mocked; nothing is invented or zero-filled."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.errors import Conflict, NotFound, PlatformNotAvailable, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus
from app.integrations.meta.facebook import FacebookPagesConnector
from app.integrations.meta.graph import GraphClient
from app.integrations.registry import override_connectors
from app.models import MetricSnapshot, OAuthToken, SocialAccount
from app.models.base import new_id
from app.security.vault import get_vault
from app.services.analytics import collect_account_metrics, list_snapshots
from app.services.auth import signup


@pytest.fixture()
def owner(db):
    user, ws = signup(db, email="metrics@example.com", password="correct-horse", name="Owner", workspace_name="Brand")
    db.commit()
    return user, ws


def _account(db, user, ws, *, platform="FACEBOOK", status=AccountStatus.CONNECTED, token=True) -> SocialAccount:
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform=platform,
        provider_account_id="page-42",
        display_name="Test Page",
        scopes="",
        status=status,
        connected_at=utcnow(),
        connected_by_id=user.id,
        owner_user_id=user.id,
    )
    db.add(account)
    db.flush()
    if token:
        token_id = new_id()
        db.add(
            OAuthToken(
                id=token_id,
                social_account_id=account.id,
                access_token_ct=get_vault().encrypt("PAGE-TOKEN", context=f"oauth_token:{token_id}:access"),
                refresh_token_ct=None,
                access_expires_at=None,
            )
        )
    db.commit()
    return account


def _connector(payload=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v21.0/page-42"
        assert request.url.params["fields"] == "followers_count,fan_count"
        if status != 200:
            return httpx.Response(status, json={"error": {"code": 190, "message": "expired"}})
        return httpx.Response(200, json=payload)

    graph = GraphClient(app_secret="meta-test-secret-not-real", version="v21.0", transport=httpx.MockTransport(handler))
    return FacebookPagesConnector(
        app_id="1", app_secret="meta-test-secret-not-real", graph_version="v21.0", client=graph
    )


def _by_name(rows):
    return {r.metric_name: r for r in rows}


def test_collects_only_values_meta_returned(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    with override_connectors(_connector({"followers_count": 1530, "fan_count": 1490})):
        rows = collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)
    by = _by_name(rows)
    assert by["followers"].availability == "AVAILABLE" and by["followers"].metric_value == 1530
    assert by["page_likes"].availability == "AVAILABLE" and by["page_likes"].metric_value == 1490
    assert by["followers"].provider == "FACEBOOK" and by["followers"].provider_account_id == "page-42"
    assert by["followers"].source_endpoint.startswith("GET /{page-id}")


def test_missing_field_is_unavailable_not_zero(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    with override_connectors(_connector({"followers_count": 12})):
        by = _by_name(collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id))
    assert by["followers"].availability == "AVAILABLE" and by["followers"].metric_value == 12
    assert by["page_likes"].availability == "UNAVAILABLE"
    assert by["page_likes"].metric_value is None
    assert by["page_likes"].unavailable_reason == "NOT_RETURNED_BY_PROVIDER"


def test_non_integer_or_boolean_values_are_not_counts(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    with override_connectors(_connector({"followers_count": "many", "fan_count": True})):
        by = _by_name(collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id))
    assert all(r.availability == "UNAVAILABLE" and r.metric_value is None for r in by.values())


def test_provider_failure_is_recorded_as_unavailable_with_reason(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    with override_connectors(_connector(status=401)):
        rows = collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)
    assert {r.availability for r in rows} == {"UNAVAILABLE"}
    assert all(r.metric_value is None and r.unavailable_reason == "TOKEN_EXPIRED" for r in rows)


def test_history_is_appended_not_overwritten(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    t1 = utcnow()
    t2 = t1 + timedelta(seconds=1)
    with override_connectors(_connector({"followers_count": 10, "fan_count": 9})):
        collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id, now=t1)
    with override_connectors(_connector({"followers_count": 14, "fan_count": 9})):
        collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id, now=t2)
    followers = list_snapshots(db, user_id=user.id, workspace_id=ws.id, account_id=account.id, metric="followers")
    assert [r.metric_value for r in followers] == [14, 10]


def test_no_connector_registered_is_explicit_not_a_fake_success(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    with override_connectors():
        with pytest.raises(PlatformNotAvailable):
            collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)
    assert db.scalars(select(MetricSnapshot)).all() == []


def test_platform_without_a_verified_metric_source_is_refused(db, owner):
    user, ws = owner
    account = _account(db, user, ws, platform="LINKEDIN")
    with pytest.raises(Unprocessable) as info:
        collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)
    assert info.value.code == "METRICS_NOT_AVAILABLE"


def test_disconnected_account_cannot_collect(db, owner):
    user, ws = owner
    account = _account(db, user, ws, status=AccountStatus.DISCONNECTED)
    with override_connectors(_connector({})):
        with pytest.raises(Conflict):
            collect_account_metrics(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)


def test_non_member_cannot_collect_or_read(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    stranger, _ = signup(db, email="stranger@example.com", password="correct-horse", name="S", workspace_name="Other")
    db.commit()
    with override_connectors(_connector({"followers_count": 1, "fan_count": 1})):
        with pytest.raises(NotFound):
            collect_account_metrics(db, user_id=stranger.id, workspace_id=ws.id, account_id=account.id)
    with pytest.raises(NotFound):
        list_snapshots(db, user_id=stranger.id, workspace_id=ws.id)


def test_database_rejects_a_value_on_an_unavailable_row(db, owner):
    user, ws = owner
    account = _account(db, user, ws)
    db.add(
        MetricSnapshot(
            id=new_id(),
            workspace_id=ws.id,
            social_account_id=account.id,
            provider="FACEBOOK",
            provider_account_id="page-42",
            metric_name="followers",
            metric_value=0,
            availability="UNAVAILABLE",
            unavailable_reason="NOT_RETURNED_BY_PROVIDER",
            source_endpoint="x",
            collected_at=utcnow(),
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
