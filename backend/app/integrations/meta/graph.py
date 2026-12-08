"""Thin client for the official Meta Graph API.

Every call goes to graph.facebook.com over HTTPS. Access tokens travel in the Authorization header
(or as a query parameter only for the OAuth code exchange, which Meta requires). Every token-bearing
call also sends `appsecret_proof`, which Meta can require for server-side calls.

Graph errors are mapped to the connector error taxonomy in `app.integrations.base`. A timeout
after a POST was sent is AMBIGUOUS, not transient: the post may already exist, so the worker must
reconcile before retrying.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

import httpx

from app.integrations.base import (
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTransient,
)

GRAPH_HOST = "https://graph.facebook.com"
DIALOG_HOST = "https://www.facebook.com"
TIMEOUT_SECONDS = 15.0

# Graph error codes that mean "too many calls" (app, user, or page level).
RATE_LIMIT_CODES = frozenset({4, 17, 32, 613})
# Graph error codes for an invalid, expired, or revoked token, or a missing permission.
AUTH_CODES = frozenset(
    {190, 102, 10, 200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212, 213, 214, 215, 216}
)


def appsecret_proof(access_token: str, app_secret: str) -> str:
    return hmac.new(app_secret.encode(), access_token.encode(), hashlib.sha256).hexdigest()


def raise_for_graph_error(response: httpx.Response) -> None:
    """Map a Meta error response to the connector error taxonomy. Shared with the Instagram connector.

    Accepts both shapes Meta uses: {"error": {...}} from the Graph API, and the flat
    {"error_type", "code", "error_message"} returned by Instagram's token endpoints.
    """
    if response.status_code < 400:
        return
    error: dict[str, Any] = {}
    try:
        body = response.json()
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            error = body["error"]
        elif isinstance(body, dict) and "error_message" in body:
            error = {"message": body["error_message"], "code": body.get("code")}
    except ValueError:
        pass
    code = error.get("code")
    message = str(error.get("message") or f"Meta returned HTTP {response.status_code}.")[:300]
    retry_after = None
    if response.headers.get("retry-after", "").isdigit():
        retry_after = int(response.headers["retry-after"])

    if response.status_code >= 500 or error.get("is_transient") is True:
        raise ProviderTransient(message, retry_after=retry_after)
    if (isinstance(code, int) and code in RATE_LIMIT_CODES) or response.status_code == 429:
        raise ProviderRateLimited(message, retry_after=retry_after)
    if isinstance(code, int) and code in AUTH_CODES:
        raise ProviderAuthError(message)
    raise ProviderRejected(message)


class GraphClient:
    def __init__(self, *, app_secret: str, version: str, transport: httpx.BaseTransport | None = None) -> None:
        self._app_secret = app_secret
        self._client = httpx.Client(
            base_url=f"{GRAPH_HOST}/{version}",
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    # --- helpers ---------------------------------------------------------------------------
    def _auth_headers(self, access_token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"}

    def _proof(self, access_token: str) -> dict[str, str]:
        return {"appsecret_proof": appsecret_proof(access_token, self._app_secret)}

    @staticmethod
    def _raise_for_graph_error(response: httpx.Response) -> None:
        raise_for_graph_error(response)

    def _send(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Send a request. POST-level network failures after sending are ambiguous."""
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            if method == "POST":
                raise ProviderAmbiguous("Meta did not confirm the post in time. It will be reconciled.") from exc
            raise ProviderTransient("Meta did not respond in time.") from exc
        except httpx.TransportError as exc:
            raise ProviderTransient("Could not reach Meta.") from exc
        self._raise_for_graph_error(response)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderAmbiguous("Meta returned an unreadable response.") from exc
        if not isinstance(data, dict):
            raise ProviderAmbiguous("Meta returned an unexpected response shape.")
        return data

    # --- public operations -----------------------------------------------------------------
    def exchange_code(self, *, client_id: str, redirect_uri: str, code: str) -> dict[str, Any]:
        return self._send(
            "GET",
            "/oauth/access_token",
            params={
                "client_id": client_id,
                "client_secret": self._app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )

    def exchange_for_long_lived(self, *, client_id: str, short_token: str) -> dict[str, Any]:
        return self._send(
            "GET",
            "/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": client_id,
                "client_secret": self._app_secret,
                "fb_exchange_token": short_token,
            },
        )

    def get(self, access_token: str, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        return self._send(
            "GET",
            path,
            params={**(params or {}), **self._proof(access_token)},
            headers=self._auth_headers(access_token),
        )

    def post(self, access_token: str, path: str, data: dict[str, str]) -> dict[str, Any]:
        return self._send(
            "POST",
            path,
            data={**data, **self._proof(access_token)},
            headers=self._auth_headers(access_token),
        )
