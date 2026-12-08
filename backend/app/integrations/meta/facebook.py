"""Facebook Pages connector (official Meta Graph API).

Connection model: a user connects a Facebook Page they manage. The Page access token is derived
from a long-lived user token, so it does not expire on a timer. Meta does not issue refresh tokens,
so refresh is unsupported and an invalid token asks the user to reconnect.

Scope of this connector (what it does and does not do):
- Connects exactly one Page per authorization. If the user manages several Pages, the connection
  is refused with PROVIDER_EXCHANGE_FAILED until Page selection exists. No Page is guessed.
- Publishes text posts to the Page feed. Media publishing is not implemented.
- Publish confirmation comes from Meta: the returned post id is stored, and status is read back
  from Meta before a post is marked published.
- Idempotency: Meta's feed endpoint has no client-supplied idempotency key, so duplicate detection
  is unsupported. The worker parks ambiguous results in NEEDS_REVIEW rather than reposting.
- Revocation: the Page token cannot revoke the user's app grant. Disconnect is local; the user
  must remove the app from Facebook settings. The disconnect response records this.

Nothing here is verified against live Meta until a real developer app and Page are tested. Automated
tests use mocked HTTP only.
"""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlencode

from app.integrations.base import (
    Connector,
    ProviderAccount,
    ProviderAmbiguous,
    ProviderRejected,
    PublishRequest,
    PublishResult,
    PublishStatus,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.meta.graph import DIALOG_HOST, GraphClient

REQUIRED_PERMISSIONS = ("pages_show_list", "pages_manage_posts")
REQUESTED_SCOPES = ("pages_show_list", "pages_manage_posts", "pages_read_engagement")


class FacebookPagesConnector(Connector):
    platform: ClassVar[str] = "FACEBOOK"
    CAPABILITIES: ClassVar[frozenset[str]] = frozenset(
        {"authorize_url", "exchange_code", "get_account", "publish", "get_publish_status", "get_insights"}
    )

    def __init__(self, *, app_id: str, app_secret: str, graph_version: str, client: GraphClient | None = None) -> None:
        self._app_id = app_id
        self._graph_version = graph_version
        self._graph = client or GraphClient(app_secret=app_secret, version=graph_version)

    # --- connect -----------------------------------------------------------------------------
    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        # Facebook Login does not use PKCE; the verifier is still stored and bound to the state.
        query = urlencode(
            {
                "client_id": self._app_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "scope": ",".join(REQUESTED_SCOPES),
                "response_type": "code",
            }
        )
        return f"{DIALOG_HOST}/{self._graph_version}/dialog/oauth?{query}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        short = self._graph.exchange_code(client_id=self._app_id, redirect_uri=redirect_uri, code=code)
        short_token = _required_str(short, "access_token")
        long = self._graph.exchange_for_long_lived(client_id=self._app_id, short_token=short_token)
        user_token = _required_str(long, "access_token")

        granted = self._granted_permissions(user_token)
        missing = [p for p in REQUIRED_PERMISSIONS if p not in granted]
        if missing:
            raise ProviderRejected(f"The Facebook authorization is missing permissions: {', '.join(missing)}.")

        pages = self._graph.get(user_token, "/me/accounts", {"fields": "id,name,access_token"}).get("data", [])
        if not isinstance(pages, list) or not pages:
            raise ProviderRejected("This Facebook account does not manage any Page.")
        if len(pages) > 1:
            raise ProviderRejected("This Facebook account manages several Pages. Page selection is not available yet.")
        page = pages[0]
        if not isinstance(page, dict) or not page.get("access_token") or not page.get("id"):
            raise ProviderRejected("Meta did not return an access token for the Page.")
        return TokenSet(
            access_token=str(page["access_token"]),
            refresh_token=None,
            expires_at=None,  # Page tokens derived from a long-lived user token do not expire on a timer.
            scopes=tuple(sorted(granted)),
        )

    def get_account(self, access_token: str) -> ProviderAccount:
        data = self._graph.get(access_token, "/me", {"fields": "id,name,username"})
        page_id = _required_str(data, "id")
        name = _required_str(data, "name")
        username = data.get("username")
        return ProviderAccount(
            provider_account_id=page_id,
            display_name=name,
            handle=str(username) if isinstance(username, str) and username else None,
        )

    def _granted_permissions(self, user_token: str) -> set[str]:
        rows = self._graph.get(user_token, "/me/permissions").get("data", [])
        if not isinstance(rows, list):
            return set()
        return {str(r["permission"]) for r in rows if isinstance(r, dict) and r.get("status") == "granted"}

    # --- publishing ----------------------------------------------------------------------------
    def publish(self, access_token: str, provider_account_id: str, request: PublishRequest) -> PublishResult:
        data = self._graph.post(access_token, f"/{provider_account_id}/feed", {"message": request.body})
        post_id = data.get("id")
        if not isinstance(post_id, str) or not post_id:
            # Success without an id cannot be confirmed. Treat as ambiguous so it is reconciled.
            raise ProviderAmbiguous("Meta did not return a post id for the Page post.")
        return PublishResult(provider_post_id=post_id, provider_post_url=None, raw={"id": post_id})

    def get_publish_status(self, access_token: str, provider_post_id: str) -> PublishStatus:
        data = self._graph.get(access_token, f"/{provider_post_id}", {"fields": "id,is_published,permalink_url"})
        published = data.get("is_published")
        permalink = data.get("permalink_url")
        return PublishStatus(
            provider_post_id=provider_post_id,
            state="PUBLISHED" if published is True else "PROCESSING",
            provider_post_url=permalink if isinstance(permalink, str) and permalink else None,
        )

    # Page-level counts documented on the Page object. Only fields Meta returns are reported; a
    # missing field stays missing and is never filled with zero.
    PAGE_INSIGHT_FIELDS: ClassVar[tuple[str, ...]] = ("followers_count", "fan_count")

    def get_insights(self, access_token: str, provider_account_id: str) -> dict[str, Any]:
        data = self._graph.get(access_token, f"/{provider_account_id}", {"fields": ",".join(self.PAGE_INSIGHT_FIELDS)})
        return {key: data[key] for key in self.PAGE_INSIGHT_FIELDS if key in data}

    def revoke(self, access_token: str) -> None:
        raise UnsupportedCapability(
            "Facebook does not let a Page token revoke the app grant. Remove the app in Facebook settings."
        )


def _required_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ProviderRejected(f"Meta did not return '{key}'.")
    return value
