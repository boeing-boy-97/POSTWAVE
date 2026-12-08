"""Runtime configuration.

Every secret is required and validated at startup. There are no fallback values:
if a secret is missing or too weak, the process refuses to start.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"

    # PostgreSQL only. Example: postgresql+psycopg://user:pass@host:5432/dbname
    database_url: str

    # HS256 signing secret for session tokens. Minimum 32 characters.
    jwt_secret: str
    jwt_expires_minutes: int = 60 * 24 * 7

    # Token encryption keys. Format: "<key_id>:<64 hex chars>[,<key_id>:<64 hex chars>...]"
    # Old keys stay listed while data encrypted with them still exists (rotation).
    encryption_keys: str
    encryption_active_key_id: str

    frontend_url: str = "http://localhost:5173"
    public_api_url: str = "http://localhost:8000"

    oauth_state_ttl_seconds: int = 600

    worker_lease_seconds: int = 300
    worker_max_attempts: int = 5
    worker_poll_seconds: float = 5.0
    # The health endpoint reports the worker as stale when its last heartbeat is older than this.
    worker_stale_seconds: int = 120
    # Comma-separated emails allowed to open the owner-only provider status page. Empty means nobody.
    platform_owner_emails: str = ""
    # JSON object mapping platform to a review state the owner has declared, e.g.
    # {"FACEBOOK": "READY_FOR_TESTING"}. Values must be one of the review states in app.integrations.status.
    provider_review_status: str = ""

    # Optional: directory with the built frontend (index.html). Served by FastAPI when set.
    serve_frontend_dir: str = ""

    # Optional AI provider (server-side key, never sent to the browser). Without it the API returns
    # labelled template output instead of pretending to be a model.
    openai_api_key: str = ""
    ai_model: str = "gpt-4o-mini"
    ai_max_tokens: int = 800

    # Optional Meta (Facebook Pages) app. Without both id and secret the Facebook connector is not
    # registered and the UI shows "not configured". Secrets stay server-side.
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_graph_version: str = "v21.0"

    # Optional Instagram API with Instagram Login (Business Login for Instagram). It has its own Instagram
    # App ID and secret, shown in the Instagram app settings, which are separate from the Facebook app.
    # Without both values the Instagram connector is not registered and the UI shows "not configured".
    # The redirect URI, when set, must match one entry registered in Instagram Business Login settings.
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    instagram_graph_version: str = "v27.0"
    instagram_redirect_uri: str = ""

    # Optional Threads API app (Threads use case in Meta app settings). Separate from Facebook and Instagram.
    # Without both values the Threads connector is not registered and the UI shows "not configured".
    threads_app_id: str = ""
    threads_app_secret: str = ""
    threads_redirect_uri: str = ""

    # Optional LinkedIn app (Share on LinkedIn and Sign In with OpenID Connect products). Without both values the
    # LinkedIn connector is not registered and the UI shows "not configured". The redirect URI, when set, must match
    # one entry in the LinkedIn app's Auth settings.
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""
    linkedin_redirect_uri: str = ""

    # Optional X (Twitter) API app, OAuth 2.0 with PKCE. Pay-per-use: the owner must fund the app in the X Developer
    # Console. Without both values the X connector is not registered and the UI shows "not configured".
    x_client_id: str = ""
    x_client_secret: str = ""
    x_redirect_uri: str = ""

    # Usage limits, set by the owner. A JSON object, for example {"posts_per_month": 500, "connected_accounts": 10,
    # "uploads_per_month": 200}. Empty means no limit. No plan is hardcoded. Invalid values stop startup.
    usage_limits: str = ""

    # Optional Google sign-in (OpenID Connect, server-side). Without both values the "Continue with
    # Google" option is hidden. Redirect URI to register in Google Cloud:
    #   <PUBLIC_API_URL>/api/auth/google/callback
    google_client_id: str = ""
    google_client_secret: str = ""

    # Firebase Authentication project id (public, not a secret). Firebase ID tokens must carry this
    # as their audience and issuer. Empty disables Firebase sign-in on this server.
    firebase_project_id: str = ""

    # API rate limiting (per client IP, per rule). Disable only in tests.
    rate_limit_enabled: bool = True

    # Optional media storage. Without Cloudinary, uploads fail explicitly (no ephemeral local disk).
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""

    @field_validator("database_url")
    @classmethod
    def _require_postgres(cls, value: str) -> str:
        if not value.startswith("postgresql"):
            raise ValueError(
                "DATABASE_URL must be a PostgreSQL URL (postgresql+psycopg://...). SQLite is not supported."
            )
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _require_strong_jwt_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters.")
        return value

    @property
    def encryption_key_map(self) -> dict[str, bytes]:
        keys: dict[str, bytes] = {}
        for entry in self.encryption_keys.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if ":" not in entry:
                raise ValueError("ENCRYPTION_KEYS entries must look like '<key_id>:<64 hex chars>'.")
            key_id, hex_key = entry.split(":", 1)
            key_id = key_id.strip()
            try:
                raw = bytes.fromhex(hex_key.strip())
            except ValueError as exc:
                raise ValueError(f"Encryption key '{key_id}' is not valid hex.") from exc
            if len(raw) != 32:
                raise ValueError(f"Encryption key '{key_id}' must decode to exactly 32 bytes (64 hex chars).")
            if key_id in keys:
                raise ValueError(f"Duplicate encryption key id '{key_id}'.")
            keys[key_id] = raw
        if not keys:
            raise ValueError("ENCRYPTION_KEYS must contain at least one key.")
        return keys

    @model_validator(mode="after")
    def _active_key_present(self) -> Settings:
        if self.encryption_active_key_id not in self.encryption_key_map:
            raise ValueError("ENCRYPTION_ACTIVE_KEY_ID must match one of the ids in ENCRYPTION_KEYS.")
        return self

    @model_validator(mode="after")
    def _provider_review_status(self) -> Settings:
        from app.integrations.status import parse_review_status

        parse_review_status(self.provider_review_status)  # raises ValueError on invalid config
        return self

    @model_validator(mode="after")
    def _google_pair(self) -> Settings:
        if bool(self.google_client_id) != bool(self.google_client_secret):
            raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _meta_pair(self) -> Settings:
        if bool(self.meta_app_id) != bool(self.meta_app_secret):
            raise ValueError("META_APP_ID and META_APP_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _instagram_pair(self) -> Settings:
        if bool(self.instagram_app_id) != bool(self.instagram_app_secret):
            raise ValueError("INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _threads_pair(self) -> Settings:
        if bool(self.threads_app_id) != bool(self.threads_app_secret):
            raise ValueError("THREADS_APP_ID and THREADS_APP_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _linkedin_pair(self) -> Settings:
        if bool(self.linkedin_client_id) != bool(self.linkedin_client_secret):
            raise ValueError("LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _x_pair(self) -> Settings:
        if bool(self.x_client_id) != bool(self.x_client_secret):
            raise ValueError("X_CLIENT_ID and X_CLIENT_SECRET must be set together.")
        return self

    @model_validator(mode="after")
    def _usage_limits_valid(self) -> Settings:
        from app.domain.usage import parse_usage_limits

        try:
            parse_usage_limits(self.usage_limits)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        return self

    @model_validator(mode="after")
    def _production_rules(self) -> Settings:
        """Production refuses to start with development defaults, placeholders, or plain-HTTP public URLs."""
        if self.app_env != "production":
            return self
        for name, value in (("FRONTEND_URL", self.frontend_url), ("PUBLIC_API_URL", self.public_api_url)):
            if not value.startswith("https://"):
                raise ValueError(f"{name} must be an https:// URL in production.")
            if "localhost" in value or "127.0.0.1" in value:
                raise ValueError(f"{name} must not point at localhost in production.")
        if "REPLACE" in self.jwt_secret.upper() or "changeme" in self.jwt_secret.lower():
            raise ValueError("JWT_SECRET looks like a placeholder. Generate a random value.")
        for key_id, key in self.encryption_key_map.items():
            if key == b"\x00" * 32 or key == b"\x01" * 32 or key == b"\x02" * 32:
                raise ValueError(f"Encryption key '{key_id}' is a placeholder. Generate a random key.")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
