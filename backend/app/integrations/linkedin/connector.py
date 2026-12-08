"""LinkedIn connector: official LinkedIn APIs (member posting).

Authorization
- The customer approves LinkedIn's official consent screen. PostWave never sees a password.
- Scopes requested: openid and profile (Sign In with LinkedIn using OpenID Connect, for identity) and
  w_member_social (Share on LinkedIn, to post as the member). Products providing these must be enabled
  in the LinkedIn developer app by the owner.
- The token response lists granted scopes. If it lists them and w_member_social is missing, the connection
  is refused before anything is stored.
- Access tokens last 60 days. LinkedIn does not issue refresh tokens to ordinary apps. When the token
  expires the customer must reconnect. Refresh is therefore unsupported here.
- Revocation: not implemented. Disconnect is local and the response says so.

Publishing (Posts API, text only)
- POST https://api.linkedin.com/rest/posts as urn:li:person:{id}. Text up to 3000 characters (checked
  before publish by platform_rules).
- A 201 response carries the new post URN in the x-restli-id header. A success without that header is
  ambiguous and goes to review, not reposted.
- A publish call that times out or fails with a server error after sending is ambiguous.
- Images and video need LinkedIn's separate upload APIs and are not implemented. Media is refused here.
- LinkedIn has no client-supplied idempotency key, so duplicate lookup is unsupported.
- Every request sends a Linkedin-Version header (YYYYMM). That version is sunset on 2027-01-15 by
  LinkedIn. It must be updated before then.

Not verified against live LinkedIn until a real member account and an enabled app are tested. Tests use
mocked HTTP only.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import quote, urlencode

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

AUTHORIZE_URL = "https://www.linkedin.com/oauth/v2/authorization"
EXCHANGE_URL = "https://www.linkedin.com/oauth/v2/accessToken"
API_ROOT = "https://api.linkedin.com"
USERINFO_PATH = "/v2/userinfo"
POSTS_PATH = "/rest/posts"
LINKEDIN_VERSION = "202601"
TIMEOUT_SECONDS = 15.0

REQUIRED_SCOPES = ("openid", "profile", "w_member_social")
POST_SCOPE = "w_member_social"


class LinkedInConnector(Connector):
    platform: ClassVar[str] = "LINKEDIN"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {"authorize_url", "exchange_code", "get_account", "publish", "get_publish_status"}
    )
    MEDIA_TYPES: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, *, client_id: str, client_secret: str, transport: httpx.BaseTransport | None = None) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    # --- transport ---------------------------------------------------------------------------
    def _send(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response = self._http.request(method, url, data=data, json=json_body, headers=headers)
        except httpx.TimeoutException as exc:
            if method == "POST":
                raise ProviderAmbiguous("LinkedIn did not confirm the request in time. It will be reconciled.") from exc
            raise ProviderTransient("LinkedIn did not respond in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderTransient("Could not reach LinkedIn.") from exc
        _raise_for_status(response)
        return response

    def _json(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderAmbiguous("LinkedIn returned an unreadable response.") from exc
        if not isinstance(body, dict):
            raise ProviderAmbiguous("LinkedIn returned an unexpected response shape.")
        return body

    @staticmethod
    def _headers(access_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access_token}",
            "X-Restli-Protocol-Version": "2.0.0",
            "Linkedin-Version": LINKEDIN_VERSION,
        }

    # --- connect -----------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        # LinkedIn's documented 3-legged flow does not use PKCE. The verifier stays bound to the state.
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "scope": " ".join(REQUIRED_SCOPES),
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        response = self._send(
            "POST",
            EXCHANGE_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        data = self._json(response)
        token = _required_str(data, "access_token")
        granted = _granted_scopes(data)
        if granted is not None and POST_SCOPE not in granted:
            raise ProviderRejected(
                "The LinkedIn authorization does not include permission to post. Reconnect and approve it."
            )
        expires_in = data.get("expires_in")
        expires_at = (
            utcnow() + timedelta(seconds=expires_in) if isinstance(expires_in, int) and expires_in > 0 else None
        )
        refresh = data.get("refresh_token") if isinstance(data.get("refresh_token"), str) else None
        return TokenSet(
            access_token=token,
            refresh_token=refresh,
            expires_at=expires_at,
            scopes=tuple(granted) if granted is not None else REQUIRED_SCOPES,
        )

    # --- account -----------------------------------------------------------------------------
    def get_account(self, access_token: str) -> ProviderAccount:
        response = self._send("GET", f"{API_ROOT}{USERINFO_PATH}", headers={"Authorization": f"Bearer {access_token}"})
        data = self._json(response)
        member_id = _required_str(data, "sub")
        name = data.get("name") if isinstance(data.get("name"), str) else None
        return ProviderAccount(
            provider_account_id=member_id,
            display_name=name or "LinkedIn member",
            handle=None,
            account_type="MEMBER",
        )

    # --- publishing --------------------------------------------------------------------------
    def validate_media(self, media_url: str, media_type: str) -> None:
        raise ProviderRejected("LinkedIn media posts are not available in PostWave yet. Send a text post.")

    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        if request.media_url is not None:
            self.validate_media(request.media_url, request.media_type or "")
        payload = {
            "author": f"urn:li:person:{provider_account_id}",
            "commentary": request.body,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        try:
            response = self._send(
                "POST",
                f"{API_ROOT}{POSTS_PATH}",
                json_body=payload,
                headers=self._headers(access_token),
            )
        except ProviderTransient as exc:
            # A server error after the post call may still have created the post. Never retry blindly.
            raise ProviderAmbiguous("LinkedIn did not confirm the post. It will be reviewed.") from exc
        post_urn = response.headers.get("x-restli-id")
        if not post_urn:
            raise ProviderAmbiguous("LinkedIn did not return a post id for the published post.")
        return PublishResult(provider_post_id=post_urn, provider_post_url=None, raw={"id": post_urn})

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        response = self._send(
            "GET",
            f"{API_ROOT}{POSTS_PATH}/{quote(provider_post_id, safe='')}",
            headers=self._headers(access_token),
        )
        data = self._json(response)
        state = data.get("lifecycleState")
        return PublishStatus(
            provider_post_id=provider_post_id,
            state=state if isinstance(state, str) else "UNKNOWN",
            provider_post_url=None,
        )

    def refresh_token(self, refresh_token: str) -> TokenSet:
        raise UnsupportedCapability("LinkedIn does not issue refresh tokens to this app. Reconnect the account.")

    def revoke(self, access_token: str) -> None:
        raise UnsupportedCapability("LinkedIn revocation is not implemented. Remove the app in LinkedIn settings.")


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    message = f"LinkedIn returned HTTP {response.status_code}."
    try:
        body = response.json()
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            message = body["message"][:300]
    except ValueError:
        pass
    retry_after = int(response.headers["retry-after"]) if response.headers.get("retry-after", "").isdigit() else None
    if response.status_code >= 500:
        raise ProviderTransient(message, retry_after=retry_after)
    if response.status_code == 429:
        raise ProviderRateLimited(message, retry_after=retry_after)
    if response.status_code in (401, 403):
        raise ProviderAuthError(message)
    raise ProviderRejected(message)


def _granted_scopes(data: dict[str, Any]) -> list[str] | None:
    scope = data.get("scope")
    if not isinstance(scope, str) or not scope.strip():
        return None
    return scope.split()


def _required_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value) == "":
        raise ProviderAmbiguous(f"LinkedIn did not return '{key}'.")
    return str(value)
