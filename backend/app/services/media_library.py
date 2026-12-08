"""Media library: record uploads, list and delete the caller's own files, and gate post media.

Rules
- Only the uploader can list, use, or delete a library file. Workspace roles do not override this.
- A post may use media only if it is an active library file owned by the caller in that workspace, or
  one of the public stock presets. Any other URL is refused. This stops posts from pointing at another
  customer's private file or at arbitrary external content.
- Deleting is a soft delete. A file that a scheduled, approved, or publishing post still uses cannot be
  deleted, because the publishing worker would fail on it.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, Conflict, NotFound
from app.core.time import utcnow
from app.domain.enums import PostStatus, Role
from app.domain.usage import UPLOADS_PER_MONTH
from app.models import ContentPost, ContentVersion
from app.models.base import new_id
from app.models.media import MediaAsset
from app.services import media as media_service
from app.services import usage
from app.services.workspaces import require_member

# Posts in these states may still publish, so their media must stay available.
IN_USE_STATUSES = (PostStatus.SCHEDULED, PostStatus.APPROVED, PostStatus.PUBLISHING, PostStatus.PENDING_APPROVAL)


def _stock_urls() -> frozenset[str]:
    return frozenset(p["url"] for p in media_service.STOCK_PRESETS)


def thumbnail_url(asset: MediaAsset) -> str | None:
    """A small preview built from the public id. Images are cropped; videos use their first frame."""
    cloud = get_settings().cloudinary_cloud_name
    if not cloud:
        return None
    if asset.resource_type == "video":
        return f"https://res.cloudinary.com/{cloud}/video/upload/so_0,c_fill,w_320,h_320,f_jpg/{asset.public_id}.jpg"
    return f"https://res.cloudinary.com/{cloud}/image/upload/c_fill,w_320,h_320,q_auto,f_auto/{asset.public_id}"


def to_dict(asset: MediaAsset) -> dict[str, object]:
    return {
        "id": asset.id,
        "workspaceId": asset.workspace_id,
        "url": asset.url,
        "thumbnailUrl": thumbnail_url(asset),
        "resourceType": asset.resource_type,
        "contentType": asset.content_type,
        "bytes": asset.bytes,
        "width": asset.width,
        "height": asset.height,
        "durationSeconds": asset.duration_seconds,
        "createdAt": asset.created_at.isoformat(),
    }


def record_upload(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    content_type: str,
    stored: dict[str, object],
    now: datetime | None = None,
) -> MediaAsset:
    require_member(db, user_id, workspace_id, Role.WRITERS)
    usage.enforce(db, workspace_id=workspace_id, metric=UPLOADS_PER_MONTH)
    resource_type = "video" if content_type.startswith("video/") else "image"
    if stored.get("resourceType") in ("image", "video"):
        resource_type = str(stored["resourceType"])
    asset = MediaAsset(
        id=new_id(),
        workspace_id=workspace_id,
        owner_user_id=user_id,
        public_id=str(stored["publicId"]),
        resource_type=resource_type,
        url=str(stored["url"]),
        content_type=content_type,
        bytes=int(stored.get("size") or 0),  # type: ignore[call-overload]
        width=_int_or_none(stored.get("width")),
        height=_int_or_none(stored.get("height")),
        duration_seconds=_float_or_none(stored.get("duration")),
        created_at=now or utcnow(),
    )
    db.add(asset)
    db.commit()
    return asset


def list_assets(db: Session, *, user_id: str, workspace_id: str) -> list[MediaAsset]:
    require_member(db, user_id, workspace_id, Role.READERS)
    return list(
        db.scalars(
            select(MediaAsset)
            .where(
                MediaAsset.workspace_id == workspace_id,
                MediaAsset.owner_user_id == user_id,
                MediaAsset.deleted_at.is_(None),
            )
            .order_by(MediaAsset.created_at.desc())
        )
    )


def _owned_active(db: Session, *, user_id: str, workspace_id: str, asset_id: str) -> MediaAsset:
    asset = db.scalar(
        select(MediaAsset).where(
            MediaAsset.id == asset_id,
            MediaAsset.workspace_id == workspace_id,
            MediaAsset.owner_user_id == user_id,
            MediaAsset.deleted_at.is_(None),
        )
    )
    if asset is None:
        # Same answer for "not yours" and "does not exist", so ids cannot be probed.
        raise NotFound("Media not found.", code="MEDIA_NOT_FOUND")
    return asset


def delete_asset(db: Session, *, user_id: str, workspace_id: str, asset_id: str, now: datetime | None = None) -> None:
    require_member(db, user_id, workspace_id, Role.WRITERS)
    asset = _owned_active(db, user_id=user_id, workspace_id=workspace_id, asset_id=asset_id)
    in_use = db.scalar(
        select(ContentVersion.id)
        .join(ContentPost, ContentPost.id == ContentVersion.post_id)
        .where(
            and_(
                ContentVersion.media_url == asset.url,
                ContentPost.workspace_id == workspace_id,
                ContentPost.status.in_(IN_USE_STATUSES),
            )
        )
        .limit(1)
    )
    if in_use is not None:
        raise Conflict(
            "This file is used by a scheduled or pending post. Remove it from those posts first.",
            code="MEDIA_IN_USE",
        )
    asset.deleted_at = now or utcnow()
    db.commit()


def require_allowed_media(db: Session, *, user_id: str, workspace_id: str, media_url: str | None) -> None:
    """Called before a post or post version stores media_url. None means no media."""
    if media_url is None:
        return
    if media_url in _stock_urls():
        return
    owned = db.scalar(
        select(MediaAsset.id).where(
            MediaAsset.workspace_id == workspace_id,
            MediaAsset.owner_user_id == user_id,
            MediaAsset.url == media_url,
            MediaAsset.deleted_at.is_(None),
        )
    )
    if owned is None:
        raise AppError(
            "Choose media from your media library or a stock image. Other links cannot be attached.",
            code="MEDIA_NOT_IN_LIBRARY",
        )


def _int_or_none(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _float_or_none(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None
