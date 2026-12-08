"""Audit trail. Records are written in the same transaction as the action they describe."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.models import AuditLog
from app.models.base import new_id

_SENSITIVE_KEYS = ("token", "secret", "password", "verifier", "code")


def _sanitize(metadata: dict[str, Any] | None) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in (metadata or {}).items():
        if any(marker in key.lower() for marker in _SENSITIVE_KEYS):
            continue
        clean[key] = value
    return clean


def record(
    db: Session,
    *,
    workspace_id: str | None,
    actor_user_id: str | None,
    action: str,
    entity_type: str,
    entity_id: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            id=new_id(),
            workspace_id=workspace_id,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            metadata_json=json.dumps(_sanitize(metadata), default=str, sort_keys=True),
            created_at=utcnow(),
        )
    )
