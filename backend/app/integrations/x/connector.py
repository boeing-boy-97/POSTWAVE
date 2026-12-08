"""X connector: X API v2 with OAuth 2.0 Authorization Code with PKCE (act for a user).

Authorization
- The customer approves X's official authorization page. PostWave never sees a password.
- PKCE (S256) is required. The verifier stored for the state is sent at the code exchange.
- Scopes requested: tweet.read and tweet.write (post), users.read (identity), offline.access (refresh token).
  The token response lists granted scopes. If it lists them and tweet.write is missing, the connection is refused.
- Access tokens last about 2 hours. The refresh token is single-use and rotates on every refresh. The new
  refresh token replaces the stored one in the same write, so an old token is never kept.
- Revocation: not implemented. Disconnect is local and the response says so.

Publishing
- POST https://api.x.com/2/tweets with JSON {"text": ...} as the user (Bearer user token). Text up to 280
  characters (checked before publish by platform_rules).
- The post id comes from data.id in the response. A success without it is ambiguous and goes to review.
- Cost: X bills per successful create request (pay-per-use credits). A post containing a URL is billed at a
  higher rate. Owners must know this before enabling X.
- A timeout or server error after the create request is ambiguous. Retrying can publish a duplicate and charge
  twice, so it is never retried automatically.
- Media, replies, polls, and quote posts are not implemented.
- X has no client-supplied idempotency key, so duplicate lookup is unsupported.

Not verified against live X until a real developer app with credits and an enrolled project is tested. Tests use
mocked HTTP only.
"""

from __future__ import annotations

import base64
from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import urlencode

import httpx

from app.core.time import utcnow
from app.integrations.base import (
    Connector,
    ProviderAccount,
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTransient,
    PublishRequest,
    PublishResult,
    PublishStatus,
    TokenSet,
    UnsupportedCapability,
)

AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
EXCHANGE_ENDPOINT = "https://api.x.com/2/oauth2/token"
API_ROOT = "https://api.x.com"
TIMEOUT_SECONDS = 15.0

REQUIRED_SCOPES = ("tweet.read", "tweet.write", "users.read", "offline.access")
POST_SCOPE = "tweet.write"


class XConnector(Connector):
    platform: ClassVar[str] = "X"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {"authorize_url", "exchange_code", "refresh_token", "get_account", "publish", "get_publish_status"}
    )
    MEDIA_TYPES: ClassVar[frozenset[str]] = frozenset()
    # Access tokens last about 2 hours. Refresh a few minutes before expiry.
    REFRESH_MARGIN: ClassVar[timedelta] = timedelta(minutes=5)

    def __init__(self, *, client_id: str, client_secret: str, transport: httpx.BaseTransport | None = None) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    # --- transport ---------------------------------------------------------------------------
    def _basic_auth(self) -> dict[str, str]:
        raw = f"{self._client_id}:{self._client_secret}".encode()
        return {"Authorization": f"Basic {base64.b64encode(raw).decode()}"}

    def _send(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._http.request(method, url, data=data, json=json_body, headers=headers)
        except httpx.TimeoutException as exc:
            if method == "POST":
                raise ProviderAmbiguous("X did not confirm the request in time. It will be reviewed.") from exc
            raise ProviderTransient("X did not respond in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderTransient("Could not reach X.") from exc
        _raise_for_status(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderAmbiguous("X returned an unreadable response.") from exc
        if not isinstance(body, dict):
            raise ProviderAmbiguous("X returned an unexpected response shape.")
        return body

    @staticmethod
    def _bearer(access_token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"}

    # --- connect -----------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(REQUIRED_SCOPES),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        data = self._send(
            "POST",
            EXCHANGE_ENDPOINT,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
                "client_id": self._client_id,
            },
            headers={**self._basic_auth(), "Content-Type": "application/x-www-form-urlencoded"},
        )
        return _token_set(data, fallback_scopes=REQUIRED_SCOPES, require_refresh=True)

    def refresh_token(self, refresh_token: str) -> TokenSet:
        data = self._send(
            "POST",
            EXCHANGE_ENDPOINT,
            data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": self._client_id},
            headers={**self._basic_auth(), "Content-Type": "application/x-www-form-urlencoded"},
        )
        # The refresh token is single-use. A refresh without a new one leaves nothing usable: reconnect.
        return _token_set(data, fallback_scopes=REQUIRED_SCOPES, require_refresh=True)

    # --- account -----------------------------------------------------------------------------
    def get_account(self, access_token: str) -> ProviderAccount:
        data = self._send("GET", f"{API_ROOT}/2/users/me", headers=self._bearer(access_token))
        user = data.get("data")
        if not isinstance(user, dict):
            raise ProviderAmbiguous("X did not return the account.")
        user_id = _required_str(user, "id")
        username = user.get("username") if isinstance(user.get("username"), str) else None
        name = user.get("name") if isinstance(user.get("name"), str) else None
        return ProviderAccount(
            provider_account_id=user_id,
            display_name=name or username or user_id,
            handle=f"@{username}" if username else None,
            account_type=None,
        )

    # --- publishing --------------------------------------------------------------------------
    def validate_media(self, media_url: str, media_type: str) -> None:
        raise ProviderRejected("X media posts are not available in PostWave yet. Send a text post.")

    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        if request.media_url is not None:
            self.validate_media(request.media_url, request.media_type or "")
        try:
            data = self._send(
                "POST",
                f"{API_ROOT}/2/tweets",
                json_body={"text": request.body},
                headers={**self._bearer(access_token), "Content-Type": "application/json"},
            )
        except ProviderTransient as exc:
            # A server error after the create call may still have created the post. Never retry blindly.
            raise ProviderAmbiguous("X did not confirm the post. It will be reviewed.") from exc
        post = data.get("data")
        post_id = post.get("id") if isinstance(post, dict) else None
        if not isinstance(post_id, str) or not post_id:
            raise ProviderAmbiguous("X did not return an id for the published post.")
        return PublishResult(
            provider_post_id=post_id,
            provider_post_url=f"https://x.com/i/web/status/{post_id}",
            raw={"id": post_id},
        )

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        data = self._send("GET", f"{API_ROOT}/2/tweets/{provider_post_id}", headers=self._bearer(access_token))
        post = data.get("data")
        if not isinstance(post, dict) or post.get("id") != provider_post_id:
            raise ProviderAmbiguous("X did not return the post.")
        return PublishStatus(
            provider_post_id=provider_post_id,
            state="PUBLISHED",
            provider_post_url=f"https://x.com/i/web/status/{provider_post_id}",
        )

    def revoke(self, access_token: str) -> None:
        raise UnsupportedCapability("X revocation is not implemented. Remove the app in X settings.")


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    message = f"X returned HTTP {response.status_code}."
    try:
        body = response.json()
        if isinstance(body, dict):
            text = body.get("detail") or body.get("error_description") or body.get("title")
            if isinstance(text, str):
                message = text[:300]
    except ValueError:
        pass
    retry_after = int(response.headers["retry-after"]) if response.headers.get("retry-after", "").isdigit() else None
    if response.status_code >= 500:
        raise ProviderTransient(message, retry_after=retry_after)
    if response.status_code == 429:
        raise ProviderRateLimited(message, retry_after=retry_after)
    if response.status_code == 401:
        raise ProviderAuthError(message)
    # 403 covers permission problems and apps that are not yet enrolled or funded. Retrying will not help.
    raise ProviderRejected(message)


def _token_set(data: dict[str, Any], *, fallback_scopes: tuple[str, ...], require_refresh: bool) -> TokenSet:
    token = _required_str(data, "access_token")
    scope = data.get("scope")
    granted = scope.split() if isinstance(scope, str) and scope.strip() else None
    if granted is not None and POST_SCOPE not in granted:
        raise ProviderRejected("The X authorization does not include permission to post. Reconnect and approve it.")
    refresh = data.get("refresh_token") if isinstance(data.get("refresh_token"), str) else None
    if require_refresh and refresh is None:
        raise ProviderAuthError("X did not return a refresh token. Reconnect the account.")
    expires_in = data.get("expires_in")
    expires_at = utcnow() + timedelta(seconds=expires_in) if isinstance(expires_in, int) and expires_in > 0 else None
    return TokenSet(
        access_token=token,
        refresh_token=refresh,
        expires_at=expires_at,
        scopes=tuple(granted) if granted is not None else fallback_scopes,
    )


def _required_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == "":
        raise ProviderAmbiguous(f"X did not return '{key}'.")
    return str(value)
