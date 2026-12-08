"""Connector interface every platform adapter implements.

Stage 1 defines the contract and the error taxonomy. No platform connector is registered yet, so
publishing fails explicitly with PLATFORM_NOT_AVAILABLE rather than pretending to succeed.

Methods a platform does not support raise `UnsupportedCapability`. Callers must handle that
explicitly. A default implementation is never a success.

Idempotency contract: `publish` receives an `idempotency_key`. If the platform supports a
client-supplied token, the connector sends it. `find_by_idempotency_key` must be authoritative,
meaning it returns a result only if the platform really holds a post with that key. The worker
relies on this to avoid duplicate posts after an ambiguous timeout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, ClassVar


class UnsupportedCapability(Exception):
    """The platform does not offer this operation through its official API."""


class ProviderError(Exception):
    code: ClassVar[str] = "PROVIDER_ERROR"

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


class ProviderTransient(ProviderError):
    """Temporary failure (5xx, network). Safe to retry because the platform did not accept the post."""

    code = "PROVIDER_UNAVAILABLE"


class ProviderRateLimited(ProviderError):
    code = "RATE_LIMITED"


class ProviderAuthError(ProviderError):
    """Token expired, revoked, or missing the required permission. Needs the user to reconnect."""

    code = "TOKEN_EXPIRED"


class ProviderRejected(ProviderError):
    """The platform rejected the content (policy, format, length). Retrying will not help."""

    code = "PROVIDER_REJECTED"


class ProviderPending(ProviderError):
    """The platform accepted an upload and is still processing it. Nothing is published yet.

    `container_id` is stored on the job and passed back on the next attempt, so the upload is never
    repeated. This does not count as a failure.
    """

    code = "PROCESSING"

    def __init__(self, message: str, *, container_id: str) -> None:
        super().__init__(message)
        self.container_id = container_id


class ProviderAmbiguous(ProviderError):
    """The request may or may not have been processed (timeout after sending, malformed success).
    The worker must reconcile before any further publish attempt."""

    code = "AMBIGUOUS_RESULT"


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProviderAccount:
    provider_account_id: str
    display_name: str
    handle: str | None = None
    account_type: str | None = None  # Only values the provider returns, for example "BUSINESS"


@dataclass(frozen=True)
class PublishRequest:
    body: str
    idempotency_key: str
    # Optional public media. Only connectors that declare media support receive a value.
    media_url: str | None = None
    media_type: str | None = None  # "IMAGE" or "VIDEO"
    # Container created by an earlier attempt of the same job, if the platform uses containers.
    container_id: str | None = None


@dataclass(frozen=True)
class PublishResult:
    provider_post_id: str | None
    provider_post_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PublishStatus:
    provider_post_id: str
    state: str  # for example "PUBLISHED", "PROCESSING", "FAILED"
    provider_post_url: str | None = None


class Connector:
    """Base class. Subclasses override the operations their platform supports."""

    platform: ClassVar[str] = ""

    # Operation names this connector implements. Used for capability checks and admin display.
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset()
    # Refresh a token this long before it expires. Connectors whose refresh window is long set it higher.
    REFRESH_MARGIN: ClassVar[timedelta] = timedelta(seconds=60)
    # Media types this connector can publish. Empty means text only.
    MEDIA_TYPES: ClassVar[frozenset[str]] = frozenset()

    def supports(self, capability: str) -> bool:
        return capability in self.CAPABILITIES

    # --- connect ---------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        raise UnsupportedCapability(f"{self.platform} does not implement authorize_url")

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        raise UnsupportedCapability(f"{self.platform} does not implement exchange_code")

    def refresh_token(self, refresh_token: str) -> TokenSet:
        raise UnsupportedCapability(f"{self.platform} does not implement refresh_token")

    def revoke(self, access_token: str) -> None:
        raise UnsupportedCapability(f"{self.platform} does not implement revoke")

    # --- account data ----------------------------------------------------------------------
    def get_account(self, access_token: str) -> ProviderAccount:
        raise UnsupportedCapability(f"{self.platform} does not implement get_account")

    def get_posts(self, access_token: str, provider_account_id: str, limit: int = 50) -> list[dict[str, Any]]:
        raise UnsupportedCapability(f"{self.platform} does not implement get_posts")

    def get_insights(self, access_token: str, provider_account_id: str) -> dict[str, Any]:
        raise UnsupportedCapability(f"{self.platform} does not implement get_insights")

    # --- publishing ------------------------------------------------------------------------
    def validate_media(self, media_url: str, media_type: str) -> None:
        raise UnsupportedCapability(f"{self.platform} does not implement validate_media")

    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        raise UnsupportedCapability(f"{self.platform} does not implement publish")

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        raise UnsupportedCapability(f"{self.platform} does not implement get_publish_status")

    def find_by_idempotency_key(
        self, access_token: str, provider_account_id: str, idempotency_key: str
    ) -> PublishResult | None:
        raise UnsupportedCapability(f"{self.platform} cannot look up posts by idempotency key")
