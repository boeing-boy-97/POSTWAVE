"""Domain errors mapped to HTTP responses with stable machine-readable codes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class AppError(Exception):
    status_code: int = 400
    code: str = "BAD_REQUEST"

    def __init__(self, message: str, *, code: str | None = None, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = details or {}


class Unauthorized(AppError):
    status_code = 401
    code = "UNAUTHORIZED"


class Forbidden(AppError):
    status_code = 403
    code = "FORBIDDEN"


class NotFound(AppError):
    status_code = 404
    code = "NOT_FOUND"


class Conflict(AppError):
    status_code = 409
    code = "CONFLICT"


class Unprocessable(AppError):
    status_code = 422
    code = "UNPROCESSABLE"


class BadGateway(AppError):
    status_code = 502
    code = "BAD_GATEWAY"


class PlatformNotAvailable(AppError):
    status_code = 501
    code = "PLATFORM_NOT_AVAILABLE"


def register_error_handlers(app: FastAPI) -> None:
    """Error bodies: {"error": "<message>", "code": "<STABLE_CODE>", "details": {...}}.

    `error` stays a plain string so the web client can display it directly.
    """

    @app.exception_handler(AppError)
    async def _handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.message, "code": exc.code, "details": exc.details},
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(part) for part in first.get("loc", ())[1:]) or "request"
        return JSONResponse(
            status_code=422,
            content={
                "error": f"Invalid value for {field}: {first.get('msg', 'not accepted')}.",
                "code": "VALIDATION_ERROR",
                "details": {},
            },
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Never leak internals. The traceback is logged by the server, not returned.
        logging.getLogger("socialpilot.api").exception("Unhandled error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "error": "Something went wrong on the server. Please try again.",
                "code": "INTERNAL_ERROR",
                "details": {},
            },
        )
