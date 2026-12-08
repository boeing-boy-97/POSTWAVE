"""Threads connector: official Threads API (graph.threads.com).

Authorization
- The customer approves the official Threads authorization window. PostWave never sees a password.
- Scopes requested: threads_basic (identity) and threads_content_publish (publish). The token response
  does not list granted scopes, so a missing permission shows up as an API error at publish time.
- The code is exchanged for a short-lived token, then for a long-lived token valid for 60 days.
- The long-lived token is refreshed through refresh_access_token once it is at least 24 hours old and
  still valid. The worker refreshes it a week before expiry. An expired token requires reconnecting.
- Refresh and access share one value. The same token is stored in both slots, as the API has no
  separate refresh token.
- Revocation: no revoke call is implemented, so disconnect is local and the response says so.

Publishing
- TEXT (up to 500 characters, checked before publish by platform_rules), single IMAGE or single VIDEO,
  each from a public https URL that Threads downloads.
- Step 1 creates a media container. Step 2 waits until the container reports FINISHED. Step 3 publishes it.
- The container id is stored on the job, so a retry reuses it and never creates a second container.
- A publish call that times out is ambiguous and goes to review. It is never retried blindly.
- Threads has no client-supplied idempotency key, so duplicate lookup is unsupported.

Not implemented: carousels, replies, insights, and posts listing. Nothing here is verified against
live Threads until a real Threads account and an app with the required permissions are tested. Tests
use mocked HTTP only.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import urlencode

import httpx

from app.core.time import utcnow
from app.integrations.base import (
    Connector,
    ProviderAccount,
    ProviderAmbiguous,
    ProviderError,
    ProviderPending,
    ProviderRejected,
    ProviderTransient,
    PublishRequest,
    PublishResult,
    PublishStatus,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.meta.graph import TIMEOUT_SECONDS, raise_for_graph_error

AUTHORIZE_URL = "https://threads.com/oauth/authorize"
GRAPH_ROOT = "https://graph.threads.com"
API_VERSION = "v1.0"

REQUIRED_PERMISSIONS = ("threads_basic", "threads_content_publish")

# Long-lived tokens can be refreshed after 24 hours. Refreshing a week before expiry leaves a margin for
# worker outages without going below that rule.
REFRESH_WINDOW = timedelta(days=7)

# Container status values from GET /{container-id}?fields=status.
_STATUS_FINISHED = "FINISHED"
_STATUS_IN_PROGRESS = "IN_PROGRESS"
_STATUS_PUBLISHED = "PUBLISHED"
_STATUS_FAILED = frozenset({"ERROR", "EXPIRED"})

_MEDIA_TYPE_MAP = {"TEXT": "TEXT", "IMAGE": "IMAGE", "VIDEO": "VIDEO"}


class ThreadsConnector(Connector):
    platform: ClassVar[str] = "THREADS"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {"authorize_url", "exchange_code", "refresh_token", "get_account", "publish", "get_publish_status"}
    )
    MEDIA_TYPES: ClassVar[frozenset[str]] = frozenset({"IMAGE", "VIDEO"})
    REFRESH_MARGIN: ClassVar[timedelta] = REFRESH_WINDOW

    def __init__(self, *, app_id: str, app_secret: str, transport: httpx.BaseTransport | None = None) -> None:
        self._app_id = app_id
        self._app_secret = app_secret
        self._http = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    # --- transport ---------------------------------------------------------------------------
    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._http.request(method, url, params=params, data=data, headers=headers)
        except httpx.TimeoutException as exc:
            if method == "POST":
                raise ProviderAmbiguous("Threads did not confirm the request in time. It will be reconciled.") from exc
            raise ProviderTransient("Threads did not respond in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderTransient("Could not reach Threads.") from exc
        raise_for_graph_error(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderAmbiguous("Threads returned an unreadable response.") from exc
        if not isinstance(body, dict):
            raise ProviderAmbiguous("Threads returned an unexpected response shape.")
        return body

    @staticmethod
    def _bearer(access_token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"}

    # --- connect -----------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        # The Threads authorization window does not document PKCE. The verifier stays bound to the state.
        query = urlencode(
            {
                "client_id": self._app_id,
                "redirect_uri": redirect_uri,
                "scope": ",".join(REQUIRED_PERMISSIONS),
                "response_type": "code",
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        short = self._send(
            "POST",
            f"{GRAPH_ROOT}/oauth/access_token",
            data={
                "client_id": self._app_id,
                "client_secret": self._app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        short_token = _required_str(short, "access_token")
        long = self._send(
            "GET",
            f"{GRAPH_ROOT}/access_token",
            params={
                "grant_type": "th_exchange_token",
                "client_secret": self._app_secret,
                "access_token": short_token,
            },
        )
        return _token_set(long)

    def refresh_token(self, refresh_token: str) -> TokenSet:
        data = self._send(
            "GET",
            f"{GRAPH_ROOT}/refresh_access_token",
            params={"grant_type": "th_refresh_token", "access_token": refresh_token},
        )
        return _token_set(data)

    # --- account -----------------------------------------------------------------------------
    def get_account(self, access_token: str) -> ProviderAccount:
        data = self._send(
            "GET",
            f"{GRAPH_ROOT}/{API_VERSION}/me",
            params={"fields": "id,username,name"},
            headers=self._bearer(access_token),
        )
        # The id is read as a string. Threads user ids can exceed the precision of a JSON number.
        account_id = _required_str(data, "id")
        username = data.get("username") if isinstance(data.get("username"), str) else None
        name = data.get("name") if isinstance(data.get("name"), str) else None
        return ProviderAccount(
            provider_account_id=account_id,
            display_name=name or username or account_id,
            handle=f"@{username}" if username else None,
            account_type=None,
        )

    # --- publishing --------------------------------------------------------------------------
    def validate_media(self, media_url: str, media_type: str) -> None:
        if media_type not in self.MEDIA_TYPES:
            raise ProviderRejected(f"Threads does not accept {media_type.lower()} media in this connector.")
        if not media_url.startswith("https://"):
            raise ProviderRejected("Threads needs a public https media URL.")

    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        container = request.container_id
        if container is None:
            container = self._create_container(access_token, provider_account_id, request)
            try:
                status = self._container_status(access_token, container)
            except ProviderError as exc:
                raise ProviderPending("Threads is processing the media.", container_id=container) from exc
        else:
            status = self._container_status(access_token, container)

        if status == _STATUS_IN_PROGRESS:
            raise ProviderPending("Threads is processing the media.", container_id=container)
        if status == _STATUS_PUBLISHED:
            # Published by an earlier attempt that did not record the result. Only a person can confirm.
            raise ProviderAmbiguous("Threads reports this post is already published. Confirm it on the platform.")
        if status in _STATUS_FAILED:
            raise ProviderRejected(f"Threads could not process this post ({status.lower()}).")
        if status != _STATUS_FINISHED:
            # Unknown or pending status: nothing has been published, so keep polling.
            raise ProviderPending("Threads is processing the media.", container_id=container)

        try:
            data = self._send(
                "POST",
                f"{GRAPH_ROOT}/{API_VERSION}/{provider_account_id}/threads_publish",
                data={"creation_id": container},
                headers=self._bearer(access_token),
            )
        except ProviderTransient as exc:
            # A server error after the publish call may still have created the post. Never retry blindly.
            raise ProviderAmbiguous("Threads did not confirm the publish. It will be reviewed.") from exc
        media_id = data.get("id")
        if not isinstance(media_id, str) or not media_id:
            raise ProviderAmbiguous("Threads did not return an id for the published post.")
        return PublishResult(provider_post_id=media_id, provider_post_url=None, raw={"id": media_id})

    def _create_container(self, access_token: str, provider_account_id: str, request: PublishRequest) -> str:
        media_type = _MEDIA_TYPE_MAP.get(request.media_type or "TEXT")
        if media_type is None:
            raise ProviderRejected("Threads does not accept this media type.")
        data: dict[str, str] = {"media_type": media_type}
        if media_type == "TEXT":
            data["text"] = request.body
        else:
            if request.media_url is None:
                raise ProviderRejected("Threads needs a public media URL for this post.")
            self.validate_media(request.media_url, media_type)
            data["text"] = request.body
            data["image_url" if media_type == "IMAGE" else "video_url"] = request.media_url
        created = self._send(
            "POST",
            f"{GRAPH_ROOT}/{API_VERSION}/{provider_account_id}/threads",
            data=data,
            headers=self._bearer(access_token),
        )
        return _required_str(created, "id")

    def _container_status(self, access_token: str, container: str) -> str:
        data = self._send(
            "GET",
            f"{GRAPH_ROOT}/{API_VERSION}/{container}",
            params={"fields": "status"},
            headers=self._bearer(access_token),
        )
        status = data.get("status")
        return status if isinstance(status, str) else ""

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        data = self._send(
            "GET",
            f"{GRAPH_ROOT}/{API_VERSION}/{provider_post_id}",
            params={"fields": "id,permalink"},
            headers=self._bearer(access_token),
        )
        post_id = _required_str(data, "id")
        permalink = data.get("permalink") if isinstance(data.get("permalink"), str) else None
        return PublishStatus(provider_post_id=post_id, state="PUBLISHED", provider_post_url=permalink)

    def revoke(self, access_token: str) -> None:
        raise UnsupportedCapability("Threads revocation is not implemented. Remove the app in Threads settings.")


def _token_set(data: dict[str, Any]) -> TokenSet:
    token = _required_str(data, "access_token")
    expires_in = data.get("expires_in")
    expires_at = None
    if isinstance(expires_in, int) and expires_in > 0:
        expires_at = utcnow() + timedelta(seconds=expires_in)
    return TokenSet(
        access_token=token,
        refresh_token=token,
        expires_at=expires_at,
        scopes=REQUIRED_PERMISSIONS,
    )


def _required_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == "":
        raise ProviderAmbiguous(f"Threads did not return '{key}'.")
    return str(value)
