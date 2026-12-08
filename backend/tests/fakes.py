"""Scriptable connector used in place of a real platform. It is test-only and never registered
in production code. Each behaviour is set per test."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from app.integrations.base import (
    Connector,
    ProviderAccount,
    PublishRequest,
    PublishResult,
    TokenSet,
)


@dataclass
class FakeConnector(Connector):
    platform: ClassVar[str] = "BLUESKY"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {
            "authorize_url",
            "exchange_code",
            "refresh_token",
            "get_account",
            "publish",
            "find_by_idempotency_key",
            "revoke",
        }
    )

    publish_behaviour: list[Any] = field(default_factory=list)  # queue of outcomes: "ok", "no_id", exception
    lookup_result: PublishResult | None = None
    lookup_supported: bool = True
    lookup_error: Exception | None = None
    publish_calls: list[PublishRequest] = field(default_factory=list)
    lookup_calls: int = 0
    exchange_error: Exception | None = None
    refresh_error: Exception | None = None
    revoked: list[str] = field(default_factory=list)
    exchanged_verifiers: list[str] = field(default_factory=list)

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        return (
            f"https://provider.test/authorize?state={state}&code_challenge={code_challenge}&redirect_uri={redirect_uri}"
        )

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        self.exchanged_verifiers.append(code_verifier)
        if self.exchange_error is not None:
            raise self.exchange_error
        return TokenSet(
            access_token=f"access-{code}",
            refresh_token=f"refresh-{code}",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            scopes=("publish",),
        )

    def refresh_token(self, refresh_token: str) -> TokenSet:
        if self.refresh_error is not None:
            raise self.refresh_error
        return TokenSet(access_token="access-refreshed", refresh_token=refresh_token, expires_at=None)

    def get_account(self, access_token: str) -> ProviderAccount:
        return ProviderAccount(provider_account_id="acct-1", display_name="Test Brand", handle="@brand")

    def revoke(self, access_token: str) -> None:
        self.revoked.append(access_token)

    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        self.publish_calls.append(request)
        behaviour = self.publish_behaviour.pop(0) if self.publish_behaviour else "ok"
        if isinstance(behaviour, Exception):
            raise behaviour
        if behaviour == "no_id":
            return PublishResult(provider_post_id=None)
        return PublishResult(
            provider_post_id=f"post-{len(self.publish_calls)}",
            provider_post_url="https://provider.test/post",
            raw={"access_token": "must-not-persist", "ok": True},
        )

    def find_by_idempotency_key(
        self, access_token: str, provider_account_id: str, idempotency_key: str
    ) -> PublishResult | None:
        self.lookup_calls += 1
        if not self.lookup_supported:
            return super().find_by_idempotency_key(access_token, provider_account_id, idempotency_key)
        if self.lookup_error is not None:
            raise self.lookup_error
        return self.lookup_result


def owned_media(db, *, user_id: str, workspace_id: str, url: str = "https://cdn.example.com/photo.jpg") -> str:
    """Test fixture (mock). Inserts a media-library row owned by `user_id`, without contacting Cloudinary.

    Returns the asset id. Each call uses a unique public id, so several assets can share a workspace.
    """
    from datetime import UTC, datetime
    from uuid import uuid4

    from app.models import MediaAsset
    from app.models.base import new_id

    asset_id = new_id()
    db.add(
        MediaAsset(
            id=asset_id,
            workspace_id=workspace_id,
            owner_user_id=user_id,
            public_id=f"test/{uuid4().hex}",
            resource_type="video" if url.endswith((".mp4", ".mov")) else "image",
            url=url,
            content_type="video/mp4" if url.endswith((".mp4", ".mov")) else "image/jpeg",
            bytes=1024,
            created_at=datetime.now(UTC),
        )
    )
    db.commit()
    return asset_id
