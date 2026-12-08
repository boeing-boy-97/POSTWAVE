"""Register Meta connectors only when their credentials are configured.

Without META_APP_ID and META_APP_SECRET nothing is registered, so the API reports the platform as
not connectable and the UI shows "not configured". No connector is ever registered with a fake
or placeholder secret.
"""

from __future__ import annotations

from app.core.config import get_settings
from app.integrations.instagram.connector import InstagramBusinessConnector
from app.integrations.linkedin.connector import LinkedInConnector
from app.integrations.meta.facebook import FacebookPagesConnector
from app.integrations.registry import get_connector, register_connector
from app.integrations.threads.connector import ThreadsConnector
from app.integrations.x.connector import XConnector


def register_configured_connectors() -> list[str]:
    """Register each Meta-family connector whose own credentials are present. Returns their platforms."""
    settings = get_settings()
    registered: list[str] = []
    if settings.meta_app_id and settings.meta_app_secret:
        if get_connector("FACEBOOK") is None:
            register_connector(
                FacebookPagesConnector(
                    app_id=settings.meta_app_id,
                    app_secret=settings.meta_app_secret,
                    graph_version=settings.meta_graph_version,
                )
            )
        registered.append("FACEBOOK")
    # Instagram has its own app id and secret (Instagram Business Login), separate from the Facebook app.
    if settings.instagram_app_id and settings.instagram_app_secret:
        if get_connector("INSTAGRAM") is None:
            register_connector(
                InstagramBusinessConnector(
                    app_id=settings.instagram_app_id,
                    app_secret=settings.instagram_app_secret,
                    graph_version=settings.instagram_graph_version,
                )
            )
        registered.append("INSTAGRAM")
    # Threads has its own app id and secret (Threads use case), separate from the Facebook and Instagram apps.
    if settings.threads_app_id and settings.threads_app_secret:
        if get_connector("THREADS") is None:
            register_connector(ThreadsConnector(app_id=settings.threads_app_id, app_secret=settings.threads_app_secret))
        registered.append("THREADS")
    # LinkedIn has its own client id and secret, separate from every Meta app.
    if settings.linkedin_client_id and settings.linkedin_client_secret:
        if get_connector("LINKEDIN") is None:
            register_connector(
                LinkedInConnector(client_id=settings.linkedin_client_id, client_secret=settings.linkedin_client_secret)
            )
        registered.append("LINKEDIN")
    # X has its own client id and secret (OAuth 2.0 user context). Pay-per-use billing applies once it is live.
    if settings.x_client_id and settings.x_client_secret:
        if get_connector("X") is None:
            register_connector(XConnector(client_id=settings.x_client_id, client_secret=settings.x_client_secret))
        registered.append("X")
    return registered
