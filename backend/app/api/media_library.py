"""Media library routes: list and delete the caller's own files in a workspace.

Upload is at POST /api/upload with a workspace_id form field (rate limited there).
Every route returns 404 for files that belong to someone else, so ids cannot be probed.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.api.deps import CurrentUser, DbSession
from app.models import User
from app.services import media_library

router = APIRouter(prefix="/api/workspaces/{workspace_id}/media", tags=["media"])


@router.get("")
def list_media(workspace_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    assets = media_library.list_assets(db, user_id=user.id, workspace_id=workspace_id)
    return {"assets": [media_library.to_dict(a) for a in assets]}


@router.delete("/{asset_id}")
def delete_media(
    workspace_id: str, asset_id: str, user: User = CurrentUser, db: Session = DbSession
) -> dict[str, bool]:
    media_library.delete_asset(db, user_id=user.id, workspace_id=workspace_id, asset_id=asset_id)
    return {"deleted": True}
