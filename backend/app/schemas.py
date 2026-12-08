"""Request and response models. Responses never include tokens, key material or password hashes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.passwords import MAX_PASSWORD_BYTES


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def _check_password(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_BYTES} bytes.")
    return value


class SignupIn(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=8, max_length=72)
    name: str = Field(min_length=1, max_length=120)
    workspace_name: str | None = Field(default=None, max_length=120)

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        return _check_password(value)


class FirebaseSigninIn(BaseModel):
    # Firebase ID token from the browser SDK. Verified server-side; never trusted as sent.
    id_token: str = Field(alias="idToken", min_length=20, max_length=8192)

    model_config = ConfigDict(populate_by_name=True)


class SigninIn(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=1, max_length=72)


class UserOut(_Out):
    id: str
    email: str
    name: str


class WorkspaceOut(_Out):
    id: str
    name: str
    role: str | None = None


class AuthOut(BaseModel):
    # Field names match the web client: res.token, res.user.
    token: str
    user: UserOut
    workspace: WorkspaceOut | None = None


class MeOut(BaseModel):
    user: UserOut


class WorkspaceCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class AccountOut(_Out):
    id: str
    platform: str
    provider_account_id: str
    display_name: str
    handle: str | None
    account_type: str | None
    status: str
    connected_at: datetime
    disconnected_at: datetime | None
    last_error_code: str | None


class ConnectOut(BaseModel):
    authorization_url: str


def _check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("timezone must be a valid IANA name, for example Asia/Kolkata.") from exc
    return value


class PostCreateIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)
    account_ids: list[str] = Field(min_length=1, max_length=20)
    timezone: str = Field(default="UTC", max_length=64)
    media_url: str | None = Field(default=None, max_length=2048)
    platform_bodies: dict[str, str] | None = Field(default=None, max_length=10)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        return _check_timezone(value)


class PostEditIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)
    account_ids: list[str] = Field(min_length=1, max_length=20)
    media_url: str | None = Field(default=None, max_length=2048)
    platform_bodies: dict[str, str] | None = Field(default=None, max_length=10)


class VersionOut(_Out):
    version_number: int
    body: str
    target_account_ids: list[str]
    content_hash: str
    created_at: datetime


class PostOut(BaseModel):
    id: str
    status: str
    body: str
    target_account_ids: list[str]
    media_url: str | None
    media_type: str | None
    platform_bodies: dict[str, str] | None = None
    latest_version_number: int
    approved_version_number: int | None
    scheduled_at: datetime | None
    timezone: str
    published_at: datetime | None
    failure_summary: str | None
    created_at: datetime
    updated_at: datetime


class ApproveIn(BaseModel):
    version_number: int = Field(ge=1)
    comment: str | None = Field(default=None, max_length=500)


class RejectIn(BaseModel):
    comment: str = Field(min_length=1, max_length=500)


class ScheduleIn(BaseModel):
    scheduled_at: datetime


class JobOut(_Out):
    id: str
    post_id: str
    social_account_id: str
    version_number: int
    status: str
    attempt_count: int
    max_attempts: int
    available_at: datetime
    provider_post_id: str | None
    provider_post_url: str | None
    last_error_code: str | None
    last_error_message: str | None
    published_at: datetime | None


class AttemptOut(_Out):
    id: str
    attempt_number: int
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error_code: str | None
    error_message: str | None


class ResolveIn(BaseModel):
    outcome: Literal["PUBLISHED", "NOT_PUBLISHED"]
    provider_post_id: str | None = Field(default=None, max_length=255)
    provider_post_url: str | None = Field(default=None, max_length=2048)


class AuditOut(_Out):
    id: str
    actor_user_id: str | None
    action: str
    entity_type: str
    entity_id: str
    metadata_json: str
    created_at: datetime


class MetricSnapshotOut(_Out):
    """One provider-sourced metric reading. `metric_value` is null unless availability is AVAILABLE."""

    id: str
    social_account_id: str
    provider: str
    provider_account_id: str
    provider_post_id: str | None
    metric_name: str
    metric_value: int | None
    availability: Literal["AVAILABLE", "UNAVAILABLE"]
    unavailable_reason: str | None
    source_endpoint: str
    collected_at: datetime


class NotificationOut(_Out):
    id: str
    workspace_id: str
    kind: str
    title: str
    body: str
    entity_type: str
    entity_id: str
    channel: Literal["in_app"]
    created_at: datetime
    read_at: datetime | None
