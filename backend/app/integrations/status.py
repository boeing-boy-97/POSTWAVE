"""Provider status for the owner-only configuration page.

Every status is derived from configuration and from which connectors are registered. Nothing here
calls a provider. Secret values are never read into the output, only whether they are set.

States
- NOT_IMPLEMENTED: no PostWave connector exists for this platform yet.
- NOT_CONFIGURED: the platform's developer credentials are not set in the environment.
- NOT_REGISTERED: credentials are set but no connector is registered (startup problem).
- UNVERIFIED: credentials are set, but the owner has not declared a review state.
- AWAITING_APPROVAL, DEVELOPMENT_ONLY, READY_FOR_TESTING, READY_FOR_PRODUCTION,
  TEMPORARILY_UNAVAILABLE: declared by the owner through PROVIDER_REVIEW_STATUS. Declaring a state
  does not make a provider live. The owner declares it after checking the provider's own console.

Not yet implemented: connection test results and last-verification timestamps. Both are returned as
null, so the page never shows a result that was not measured.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.domain.enums import Platform
from app.integrations.instagram.connector import REQUIRED_PERMISSIONS as INSTAGRAM_PERMISSIONS
from app.integrations.linkedin.connector import REQUIRED_SCOPES as LINKEDIN_PERMISSIONS
from app.integrations.meta.facebook import REQUESTED_SCOPES as FACEBOOK_SCOPES
from app.integrations.threads.connector import REQUIRED_PERMISSIONS as THREADS_PERMISSIONS
from app.integrations.x.connector import REQUIRED_SCOPES as X_PERMISSIONS

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
NOT_CONFIGURED = "NOT_CONFIGURED"
NOT_REGISTERED = "NOT_REGISTERED"
UNVERIFIED = "UNVERIFIED"

REVIEW_STATES = (
    "AWAITING_APPROVAL",
    "DEVELOPMENT_ONLY",
    "READY_FOR_TESTING",
    "READY_FOR_PRODUCTION",
    "TEMPORARILY_UNAVAILABLE",
)


@dataclass(frozen=True)
class ProviderSpec:
    platform: str
    name: str
    # Settings attribute names. All must be set for credentials to count as configured.
    credential_fields: tuple[str, ...]
    permissions: tuple[str, ...]
    restrictions: str


SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        Platform.FACEBOOK,
        "Facebook Pages",
        ("meta_app_id", "meta_app_secret"),
        tuple(FACEBOOK_SCOPES),
        "Exactly one Page must be selected. Text feed posts only. Media, scheduling, and reconnect checks "
        "are not implemented.",
    ),
    ProviderSpec(
        Platform.INSTAGRAM,
        "Instagram",
        ("instagram_app_id", "instagram_app_secret"),
        tuple(INSTAGRAM_PERMISSIONS),
        "Professional accounts only. Single JPEG image or single video. Carousels are not implemented. "
        "No live verification yet.",
    ),
    ProviderSpec(
        Platform.LINKEDIN,
        "LinkedIn",
        ("linkedin_client_id", "linkedin_client_secret"),
        tuple(LINKEDIN_PERMISSIONS),
        "Text posts to the member's own feed only. Up to 3000 characters. Images, video, and company pages are not "
        "implemented. Access tokens last 60 days and cannot be refreshed, so members reconnect when they expire. "
        "Requires the Share on LinkedIn and Sign In with OpenID Connect products. No live verification yet.",
    ),
    ProviderSpec(Platform.YOUTUBE, "YouTube", (), (), "No connector."),
    ProviderSpec(Platform.TIKTOK, "TikTok", (), (), "No connector."),
    ProviderSpec(
        Platform.X,
        "X (Twitter)",
        ("x_client_id", "x_client_secret"),
        tuple(X_PERMISSIONS),
        "Text posts only, up to 280 characters. Pay-per-use: each create request is billed, and a post containing "
        "a URL is billed at a higher rate. Media, replies, and quote posts are not implemented. Access tokens last "
        "about 2 hours and refresh tokens rotate on use. Billing and rate limits are from third-party summaries and "
        "must be confirmed in the X Developer Console. No live verification yet.",
    ),
    ProviderSpec(Platform.BLUESKY, "Bluesky", (), (), "No connector. On hold."),
    ProviderSpec(Platform.MASTODON, "Mastodon", (), (), "No connector. On hold."),
    ProviderSpec(Platform.PINTEREST, "Pinterest", (), (), "No connector."),
    ProviderSpec(
        Platform.THREADS,
        "Threads",
        ("threads_app_id", "threads_app_secret"),
        tuple(THREADS_PERMISSIONS),
        "Single text, image, or video post. Text is limited to 500 characters. Publishing to accounts other "
        "than app testers needs App Review approval for threads_content_publish. Carousels, replies, and "
        "insights are not implemented. No live verification yet.",
    ),
)


def parse_review_status(raw: str) -> dict[str, str]:
    """Parse PROVIDER_REVIEW_STATUS. Empty means nothing declared. Unknown platforms or states are errors."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("PROVIDER_REVIEW_STATUS must be a JSON object.") from exc
    if not isinstance(data, dict):
        raise ValueError("PROVIDER_REVIEW_STATUS must be a JSON object.")
    out: dict[str, str] = {}
    for platform, state in data.items():
        if platform not in Platform.ALL:
            raise ValueError(f"PROVIDER_REVIEW_STATUS names an unknown platform: {platform}.")
        if state not in REVIEW_STATES:
            raise ValueError(f"PROVIDER_REVIEW_STATUS has an invalid state for {platform}.")
        out[platform] = state
    return out


def owner_emails(settings: Settings) -> frozenset[str]:
    return frozenset(e.strip().lower() for e in settings.platform_owner_emails.split(",") if e.strip())


def is_platform_owner(settings: Settings, email: str) -> bool:
    return email.strip().lower() in owner_emails(settings)


def provider_statuses(settings: Settings, registered: set[str], redirect_uri_for: Any) -> list[dict[str, Any]]:
    declared = parse_review_status(settings.provider_review_status)
    rows: list[dict[str, Any]] = []
    for spec in SPECS:
        credentials = bool(spec.credential_fields) and all(
            bool(getattr(settings, field)) for field in spec.credential_fields
        )
        connectable = spec.platform in registered
        if not spec.credential_fields:
            state = NOT_IMPLEMENTED
        elif not credentials:
            state = NOT_CONFIGURED
        elif not connectable:
            state = NOT_REGISTERED
        else:
            state = declared.get(spec.platform, UNVERIFIED)
        rows.append(
            {
                "platform": spec.platform,
                "name": spec.name,
                "state": state,
                "credentials_configured": credentials,
                "connectable": connectable,
                "callback_url": redirect_uri_for(spec.platform) if spec.credential_fields else None,
                "required_permissions": list(spec.permissions),
                "restrictions": spec.restrictions,
                "declared_review_state": declared.get(spec.platform),
                "connection_test": None,
                "last_verified_at": None,
            }
        )
    return rows
