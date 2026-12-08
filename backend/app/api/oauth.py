"""Provider redirect target. Every outcome, including errors, redirects the browser back to the app.

The callback never returns tokens and never echoes provider error text (it could contain user data).
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse

from app.core.config import get_settings
from app.core.errors import AppError
from app.database.session import session_factory, set_rls_system
from app.services.accounts import complete_connection

logger = logging.getLogger("socialpilot.oauth")
router = APIRouter(prefix="/api/oauth")


def _back(params: dict[str, str]) -> RedirectResponse:
    base = get_settings().frontend_url.rstrip("/")
    return RedirectResponse(f"{base}/accounts?{urlencode(params)}", status_code=302)


@router.get("/{platform}/callback")
def oauth_callback(
    platform: str,
    code: str | None = Query(default=None, max_length=4096),
    state: str | None = Query(default=None, max_length=512),
    error: str | None = Query(default=None, max_length=128),
) -> RedirectResponse:
    key = platform.upper()
    if error:
        # The user denied access or the provider reported an error. Nothing is stored.
        return _back({"platform": key, "status": "denied", "reason": error[:64]})
    if not code or not state:
        return _back({"platform": key, "status": "error", "reason": "MISSING_PARAMETERS"})

    factory = session_factory()
    with factory() as db:
        # Pre-auth browser redirect. The signed, single-use state identifies the workspace and user.
        set_rls_system(db)
        try:
            account_id = complete_connection(db, platform=key, state=state, code=code).id
        except AppError as exc:
            logger.info("OAuth callback rejected: %s", exc.code)
            return _back({"platform": key, "status": "error", "reason": exc.code})
        except Exception:
            logger.exception("OAuth callback failed unexpectedly")
            return _back({"platform": key, "status": "error", "reason": "INTERNAL_ERROR"})
    return _back({"platform": key, "status": "connected", "account_id": account_id})
