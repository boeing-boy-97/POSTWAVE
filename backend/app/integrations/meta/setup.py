"""Register Meta connectors only when their credentials are configured.

Without META_APP_ID and META_APP_SECRET nothing is registered, so the API reports the platform as
not connectable and the UI shows "not configured". No connector is ever registered with a fake
or placeholder secret.
"""

from __future__ import annotations

from app.core.config import get_settings
from app.integrations.meta.facebook import FacebookPagesConnector
from app.integrations.registry import get_connector, register_connector


def register_configured_connectors() -> list[str]:
    settings = get_settings()
    if not (settings.meta_app_id and settings.meta_app_secret):
        return []
    if get_connector("FACEBOOK") is None:
        register_connector(
            FacebookPagesConnector(
                app_id=settings.meta_app_id,
                app_secret=settings.meta_app_secret,
                graph_version=settings.meta_graph_version,
            )
        )
    return ["FACEBOOK"]
