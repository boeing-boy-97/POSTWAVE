"""Baseline security headers for API responses.

Content-Security-Policy is deliberately not set here. The SPA is served by this process when
SERVE_FRONTEND_DIR is set, and a strict CSP can break the Firebase and Google sign-in scripts. Add it
only after testing login in a browser.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response


def install_security_headers(app: FastAPI, *, hsts: bool) -> None:
    @app.middleware("http")
    async def _headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if hsts:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response
