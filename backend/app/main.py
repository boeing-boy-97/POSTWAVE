"""FastAPI application factory. Run with: uvicorn app.main:app"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.firebase_auth import router as firebase_auth_router
from app.api.google_auth import router as google_auth_router
from app.api.library import router as library_router
from app.api.media_library import router as media_library_router
from app.api.oauth import router as oauth_router
from app.api.owner import router as owner_router
from app.api.routes import router as api_router
from app.core.config import get_settings
from app.core.errors import NotFound, register_error_handlers
from app.database.session import get_engine
from app.security.headers import install_security_headers
from app.security.rate_limit import FixedWindowLimiter, install_rate_limit


def create_app() -> FastAPI:
    settings = get_settings()
    from app.integrations.meta.setup import register_configured_connectors

    register_configured_connectors()
    app = FastAPI(
        title="SocialPilot AI API",
        version="1.0.0",
        docs_url="/api/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    )
    # Only the configured frontend may call the API from a browser. No wildcard origins.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_url.rstrip("/")],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    register_error_handlers(app)
    # Installed before routers so every API response, including errors, carries the headers.
    install_security_headers(app, hsts=settings.app_env == "production")
    if settings.rate_limit_enabled:
        install_rate_limit(app, FixedWindowLimiter())
    app.include_router(api_router)
    app.include_router(library_router)
    app.include_router(media_library_router)
    app.include_router(oauth_router)
    app.include_router(owner_router)
    app.include_router(google_auth_router)
    app.include_router(firebase_auth_router)

    @app.get("/api/health", tags=["ops"])
    def health() -> dict[str, str]:
        # Reports liveness and database reachability. Does not reveal configuration.
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/api/health/worker", tags=["ops"])
    def worker_health() -> dict[str, object]:
        # Reports whether a publishing worker has recently recorded a heartbeat. Returns no worker ids.

        from sqlalchemy import func, select

        from app.core.time import utcnow
        from app.database.session import session_factory, set_rls_system
        from app.models.ops import WorkerHeartbeat

        with session_factory()() as db:
            set_rls_system(db)
            latest = db.scalar(select(func.max(WorkerHeartbeat.last_seen_at)))
        threshold = settings.worker_stale_seconds
        if latest is None:
            return {"status": "missing", "seconds_since_heartbeat": None, "stale_after_seconds": threshold}
        age = int((utcnow() - latest).total_seconds())
        status = "stale" if age > threshold else "ok"
        return {"status": status, "seconds_since_heartbeat": max(age, 0), "stale_after_seconds": threshold}

    if settings.serve_frontend_dir:
        root = Path(settings.serve_frontend_dir).resolve()
        index = root / "index.html"
        if index.is_file():
            app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

            @app.get("/{full_path:path}", include_in_schema=False)
            def spa(full_path: str) -> FileResponse:
                if full_path == "api" or full_path.startswith("api/"):
                    # Unknown API paths must stay JSON 404s, never the HTML shell.
                    raise NotFound("No such API endpoint.", code="NOT_FOUND")
                candidate = (root / full_path).resolve()
                if full_path and candidate.is_file() and root in candidate.parents:
                    return FileResponse(candidate)
                return FileResponse(index)

    return app


app = create_app()
