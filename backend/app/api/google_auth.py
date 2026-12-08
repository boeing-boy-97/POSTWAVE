"""Google sign-in routes. The callback hands the session token to the SPA in the URL fragment.

The fragment is never sent to any server, so the token stays out of access logs and Referer headers.
Errors go back to the sign-in page as a short code. No provider detail is shown.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.deps import AuthDbSession
from app.core.config import get_settings
from app.core.errors import AppError
from app.security import firebase as firebase_security
from app.services import google_auth

router = APIRouter(prefix="/api/auth")


def _frontend(path: str) -> str:
    return get_settings().frontend_url.rstrip("/") + path


@router.get("/providers")
def providers() -> dict[str, bool]:
    """Which sign-in options are available. Contains no secrets, only booleans."""
    return {"password": True, "google": google_auth.is_configured(), "firebase": firebase_security.is_configured()}


@router.get("/google/start")
def google_start() -> RedirectResponse:
    if not google_auth.is_configured():
        return RedirectResponse(_frontend("/?auth_error=GOOGLE_NOT_CONFIGURED"), status_code=302)
    return RedirectResponse(google_auth.start_url(), status_code=302)


@router.get("/google/callback")
def google_callback(
    code: str | None = Query(default=None, max_length=2048),
    state: str | None = Query(default=None, max_length=4096),
    error: str | None = Query(default=None, max_length=64),
    db: Session = AuthDbSession,
) -> RedirectResponse:
    if error:
        return RedirectResponse(_frontend("/?auth_error=GOOGLE_DENIED"), status_code=302)
    if not code or not state:
        return RedirectResponse(_frontend("/?auth_error=MISSING_PARAMETERS"), status_code=302)
    try:
        _user, token = google_auth.finish_sign_in(db, code=code, state=state)
    except AppError as exc:
        db.rollback()
        return RedirectResponse(_frontend(f"/?auth_error={quote(exc.code)}"), status_code=302)
    return RedirectResponse(_frontend(f"/auth/callback#token={quote(token)}"), status_code=302)
