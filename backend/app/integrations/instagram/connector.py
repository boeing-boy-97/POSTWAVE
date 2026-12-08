"""Instagram connector: Instagram API with Instagram Login (Business Login for Instagram).

Why this flow: it is the official Instagram API for professional accounts (Business or Creator) that
does not require a Facebook Page to be linked for publishing. It uses its own Instagram App ID and
secret, its own token endpoints, and the permissions below. It does not mix with the Facebook Login
flow in the Facebook connector, and it never uses Facebook Page tokens.

Authorization
- The customer approves the official Instagram authorization screen. PostWave never sees a password.
- Scopes requested: instagram_business_basic (identity) and instagram_business_content_publish (publish).
  Both must be granted. A missing permission is refused before anything is stored.
- Instagram Login does not document PKCE, so the verifier stored for the state is not sent to Instagram.
  The state itself is single-use, hashed, expiring, and bound to the user, workspace and platform.

Tokens
- The code is exchanged for a short-lived token, then for a long-lived token valid for about 60 days.
- Meta refreshes the long-lived token itself (ig_refresh_token). The token is refreshed only when it is
  at least 24 hours old and still valid. The worker refreshes it a week before it expires, well inside
  that window. A token that expires unrefreshed requires the customer to reconnect.
- The same long-lived value is stored in both token slots, because Instagram has no separate refresh
  token. Revocation: Instagram has no revoke call in this flow that this connector relies on, so
  disconnect is local and the customer must remove the app in Instagram settings. The response says so.

Publishing (Content Publishing API)
- Single image (JPEG) or single video (REELS, MP4 or MOV). Carousels are not implemented.
- Step 1 creates a media container. Step 2 waits until the container reports FINISHED. Step 3 publishes it.
- The container id is returned to the worker and stored on the job. A retry reuses the same container and
  never creates a second one. A publish that times out is ambiguous and goes to review, not retried.
- A post is reported published only after Meta returns a media id from media_publish.

Nothing here is verified against live Instagram until a real professional account and an approved app
are tested. Automated tests use mocked HTTP only.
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
)
from app.integrations.meta.graph import TIMEOUT_SECONDS, raise_for_graph_error

AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
CODE_EXCHANGE_ENDPOINT = "https://api.instagram.com/oauth/access_token"
GRAPH_ROOT = "https://graph.instagram.com"

REQUIRED_PERMISSIONS = ("instagram_business_basic", "instagram_business_content_publish")
PROFESSIONAL_ACCOUNT_TYPES = frozenset({"BUSINESS", "MEDIA_CREATOR"})

# Meta allows a long-lived token to be refreshed once it is 24 hours old. Refreshing a week early keeps
# a margin for worker outages without breaking that rule.
REFRESH_WINDOW = timedelta(days=7)

# Container status values from GET /{container-id}?fields=status_code.
_STATUS_FINISHED = "FINISHED"
_STATUS_IN_PROGRESS = "IN_PROGRESS"
_STATUS_PUBLISHED = "PUBLISHED"
_STATUS_FAILED = frozenset({"ERROR", "EXPIRED"})


class InstagramBusinessConnector(Connector):
    platform: ClassVar[str] = "INSTAGRAM"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {"authorize_url", "exchange_code", "refresh_token", "get_account", "publish", "get_publish_status"}
    )
    MEDIA_TYPES: ClassVar[frozenset[str]] = frozenset({"IMAGE", "VIDEO"})
    REFRESH_MARGIN: ClassVar[timedelta] = REFRESH_WINDOW

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        graph_version: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._app_id = app_id
        self._app_secret = app_secret
        self._version = graph_version
        self._http = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    # --- connect -----------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "client_id": self._app_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": ",".join(REQUIRED_PERMISSIONS),
                "state": state,
                # Ask Instagram to show the login screen even if another account is signed in,
                # so the customer chooses which professional account to connect.
                "force_reauth": "true",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        # Instagram appends "#_" to the redirect. Anything after "#" is not part of the code.
        clean_code = code.split("#", 1)[0]
        short = self._post_form(
            CODE_EXCHANGE_ENDPOINT,
            {
                "client_id": self._app_id,
                "client_secret": self._app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code": clean_code,
            },
        )
        rows = short.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise ProviderRejected("Instagram did not return an access token.")
        first = rows[0]
        short_token = _required_str(first, "access_token")
        granted = _granted_permissions(first.get("permissions"))
        missing = [p for p in REQUIRED_PERMISSIONS if p not in granted]
        if missing:
            raise ProviderRejected(f"The Instagram authorization is missing permissions: {', '.join(missing)}.")

        long = self._get(
            f"{GRAPH_ROOT}/access_token",
            {"grant_type": "ig_exchange_token", "client_secret": self._app_secret, "access_token": short_token},
        )
        return _token_set(long, granted)

    def refresh_token(self, refresh_token: str) -> TokenSet:
        data = self._get(
            f"{GRAPH_ROOT}/refresh_access_token",
            {"grant_type": "ig_refresh_token", "access_token": refresh_token},
        )
        return _token_set(data, granted=())

    # --- account -----------------------------------------------------------------------------
    def get_account(self, access_token: str) -> ProviderAccount:
        data = self._get(
            f"{GRAPH_ROOT}/{self._version}/me",
            {"fields": "user_id,username,name,account_type"},
            token=access_token,
        )
        account_type = data.get("account_type")
        if not isinstance(account_type, str) or account_type not in PROFESSIONAL_ACCOUNT_TYPES:
            raise ProviderRejected("Only Instagram Business or Creator accounts can be connected.")
        account_id = data.get("user_id") or data.get("id")
        if not isinstance(account_id, str) or not account_id:
            raise ProviderRejected("Instagram did not return the account identity.")
        username = data.get("username")
        name = data.get("name")
        handle = str(username) if isinstance(username, str) and username else None
        display = str(name) if isinstance(name, str) and name else (handle or account_id)
        return ProviderAccount(
            provider_account_id=account_id,
            display_name=display,
            handle=handle,
            account_type=account_type,
        )

    # --- publishing ----------------------------------------------------------------------------
    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        container = request.container_id
        if container is None:
            container = self._create_container(access_token, provider_account_id, request)
            # Check once right away: images are often ready at once. Otherwise the worker polls later.
            try:
                status = self._container_status(access_token, container)
            except ProviderError as exc:
                raise ProviderPending("Instagram is processing the media.", container_id=container) from exc
        else:
            status = self._container_status(access_token, container)

        if status == _STATUS_IN_PROGRESS:
            raise ProviderPending("Instagram is processing the media.", container_id=container)
        if status == _STATUS_PUBLISHED:
            # Published by an earlier attempt that did not record the result. Only a person can confirm.
            raise ProviderAmbiguous("Instagram reports this media is already published. Confirm it on the platform.")
        if status in _STATUS_FAILED:
            raise ProviderRejected(f"Instagram could not process this media ({status.lower()}).")
        if status != _STATUS_FINISHED:
            # Unknown or pending status: nothing has been published, so keep polling.
            raise ProviderPending("Instagram is processing the media.", container_id=container)

        try:
            data = self._post(
                access_token,
                f"{GRAPH_ROOT}/{self._version}/{provider_account_id}/media_publish",
                {"creation_id": container},
            )
        except ProviderTransient as exc:
            # A server error after the publish call may still have created the post. Never retry blindly.
            raise ProviderAmbiguous("Instagram did not confirm the publish. It will be reviewed.") from exc
        media_id = data.get("id")
        if not isinstance(media_id, str) or not media_id:
            # Success without an id cannot be confirmed. Treat as ambiguous so it is reviewed, not reposted.
            raise ProviderAmbiguous("Instagram did not return a media id for the published post.")
        return PublishResult(provider_post_id=media_id, provider_post_url=None, raw={"id": media_id})

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        data = self._get(
            f"{GRAPH_ROOT}/{self._version}/{provider_post_id}",
            {"fields": "id,permalink"},
            token=access_token,
        )
        if data.get("id") != provider_post_id:
            raise ProviderAmbiguous("Instagram returned a different media id than requested.")
        permalink = data.get("permalink")
        return PublishStatus(
            provider_post_id=provider_post_id,
            state="PUBLISHED",
            provider_post_url=permalink if isinstance(permalink, str) and permalink else None,
        )

    # --- helpers -------------------------------------------------------------------------------
    def _create_container(self, token: str, account_id: str, request: PublishRequest) -> str:
        if request.media_url is None or request.media_type not in self.MEDIA_TYPES:
            raise ProviderRejected("Instagram posts need a public image or video.")
        fields: dict[str, str] = {"caption": request.body}
        if request.media_type == "IMAGE":
            fields["image_url"] = request.media_url
        else:
            fields["media_type"] = "REELS"
            fields["video_url"] = request.media_url
        data = self._post(token, f"{GRAPH_ROOT}/{self._version}/{account_id}/media", fields)
        container = data.get("id")
        if not isinstance(container, str) or not container:
            # Without a container id nothing can be published from this attempt. Nothing is posted either.
            raise ProviderTransient("Instagram did not create a media container. It will be retried.")
        return container

    def _container_status(self, token: str, container: str) -> str:
        data = self._get(
            f"{GRAPH_ROOT}/{self._version}/{container}",
            {"fields": "status_code"},
            token=token,
        )
        status = data.get("status_code")
        return status if isinstance(status, str) else ""

    def _get(self, url: str, params: dict[str, str], *, token: str | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return self._send("GET", url, params=params, headers=headers)

    def _post(self, token: str, url: str, form: dict[str, str]) -> dict[str, Any]:
        return self._send("POST", url, data=form, headers={"Authorization": f"Bearer {token}"})

    def _post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        return self._send("POST", url, data=form)

    def _send(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            if method == "POST":
                raise ProviderAmbiguous("Instagram did not confirm the request in time. It will be reviewed.") from exc
            raise ProviderTransient("Instagram did not respond in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderTransient("Could not reach Instagram.") from exc
        raise_for_graph_error(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderAmbiguous("Instagram returned an unreadable response.") from exc
        if not isinstance(data, dict):
            raise ProviderAmbiguous("Instagram returned an unexpected response shape.")
        return data


def _granted_permissions(value: object) -> set[str]:
    if isinstance(value, str):
        return {part.strip() for part in value.split(",") if part.strip()}
    if isinstance(value, list):
        return {str(part) for part in value}
    return set()


def _token_set(data: dict[str, Any], granted: tuple[str, ...] | set[str]) -> TokenSet:
    token = _required_str(data, "access_token")
    expires_in = data.get("expires_in")
    expires_at = None
    if isinstance(expires_in, int) and expires_in > 0:
        expires_at = utcnow() + timedelta(seconds=expires_in)
    # Instagram has no separate refresh token. The long-lived token is what gets refreshed.
    return TokenSet(
        access_token=token,
        refresh_token=token,
        expires_at=expires_at,
        scopes=tuple(sorted(granted)),
    )


def _required_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ProviderRejected(f"Instagram did not return '{key}'.")
    return value
