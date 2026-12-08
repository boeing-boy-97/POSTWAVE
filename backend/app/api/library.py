"""Legacy-compatible routes for the content library, AI helpers, analytics and uploads.

Paths and response envelopes match what the web app already calls ({success, data}). All routes need
a session. Library data belongs to the signed-in user.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.domain.enums import Role
from app.models import AIGeneration, BrandDocument, Campaign, Template, User
from app.models.base import new_id
from app.services import ai as ai_service
from app.services import library, media, media_library
from app.services.library import DEFAULT_BRAND_VOICE
from app.services.workspaces import require_member

router = APIRouter(prefix="/api")

BRAND_TYPES = ("GUIDELINE", "PRODUCT_SPEC", "FAQ", "WEBSITE", "TOP_POST")
PLATFORMS = ("INSTAGRAM", "LINKEDIN", "TWITTER", "X", "YOUTUBE", "FACEBOOK", "THREADS", "TIKTOK", "TELEGRAM")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


# --- schemas -------------------------------------------------------------------------------------
class BrandDocIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    docType: str = "GUIDELINE"
    content: str = Field(min_length=10, max_length=20000)
    summary: str | None = Field(default=None, max_length=500)
    tags: list[str] | None = Field(default=None, max_length=20)

    @field_validator("docType")
    @classmethod
    def _doc_type(cls, value: str) -> str:
        if value not in BRAND_TYPES:
            raise ValueError(f"must be one of {', '.join(BRAND_TYPES)}")
        return value


class BrandVoiceIn(BaseModel):
    brandVoice: str = Field(min_length=5, max_length=500)


class TemplateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=10000)
    mediaUrls: list[str] | None = Field(default=None, max_length=20)
    platforms: list[str] | None = Field(default=None, max_length=20)


class CampaignIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    objective: str = Field(min_length=2, max_length=2000)
    durationDays: int = Field(default=7, ge=1, le=30)
    targetPlatforms: list[str] = Field(min_length=1, max_length=10)


class AIGenerateIn(BaseModel):
    topic: str = Field(min_length=2, max_length=2000)
    platform: str = "INSTAGRAM"
    tone: str = Field(default="Professional & Engaging", max_length=120)
    targetAudience: str | None = Field(default=None, max_length=300)
    additionalInstructions: str | None = Field(default=None, max_length=2000)


class AdaptIn(BaseModel):
    masterContent: str = Field(min_length=5, max_length=10000)


# --- serializers ---------------------------------------------------------------------------------
def _doc(d: BrandDocument) -> dict[str, Any]:
    import json

    return {
        "id": d.id,
        "title": d.title,
        "docType": d.doc_type,
        "content": d.content,
        "summary": d.summary,
        "tags": json.loads(d.tags_json or "[]"),
        "fileUrl": None,
        "createdAt": _iso(d.created_at),
    }


def _template(t: Template) -> dict[str, Any]:
    import json

    return {
        "id": t.id,
        "title": t.title,
        "content": t.content,
        "mediaUrls": json.loads(t.media_urls_json or "[]"),
        "platforms": json.loads(t.platforms_json or "[]"),
        "createdAt": _iso(t.created_at),
    }


def _campaign(c: Campaign) -> dict[str, Any]:
    import json

    return {
        "id": c.id,
        "name": c.name,
        "objective": c.objective,
        "durationDays": c.duration_days,
        "targetPlatforms": json.loads(c.target_platforms_json or "[]"),
        "sequence": json.loads(c.sequence_json or "[]"),
        "status": c.status,
        "source": c.source,
        "createdAt": _iso(c.created_at),
    }


# --- brand ---------------------------------------------------------------------------------------
@router.get("/brand")
def list_brand(user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    return {
        "success": True,
        "brandVoice": library.brand_voice(db, user.id) or DEFAULT_BRAND_VOICE,
        "data": [_doc(d) for d in library.list_brand_docs(db, user.id)],
    }


@router.post("/brand", status_code=201)
def create_brand(body: BrandDocIn, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    doc = library.create_brand_doc(
        db,
        user.id,
        title=body.title.strip(),
        doc_type=body.docType,
        body=body.content,
        summary=body.summary,
        tags=body.tags or [],
    )
    return {"success": True, "data": _doc(doc)}


@router.put("/brand/voice")
def update_voice(body: BrandVoiceIn, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    return {"success": True, "brandVoice": library.set_brand_voice(db, user.id, body.brandVoice.strip())}


@router.delete("/brand/{doc_id}")
def delete_brand(doc_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    library.delete_brand_doc(db, user.id, doc_id)
    return {"success": True, "message": "Document deleted successfully", "id": doc_id}


# --- templates -----------------------------------------------------------------------------------
@router.get("/templates")
def list_templates(user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    return {"success": True, "data": [_template(t) for t in library.list_templates(db, user.id)]}


@router.post("/templates", status_code=201)
def create_template(body: TemplateIn, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    row = library.create_template(
        db,
        user.id,
        title=body.title.strip(),
        body=body.content,
        media_urls=body.mediaUrls or [],
        platforms=body.platforms or [],
    )
    return {"success": True, "data": _template(row)}


@router.delete("/templates/{template_id}")
def delete_template(template_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    library.delete_template(db, user.id, template_id)
    return {"success": True, "message": "Template deleted", "id": template_id}


# --- campaigns -----------------------------------------------------------------------------------
@router.get("/campaigns")
def list_campaigns(user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    return {"success": True, "data": [_campaign(c) for c in library.list_campaigns(db, user.id)]}


@router.post("/campaigns/generate", status_code=201)
def generate_campaign(body: CampaignIn, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    row = library.generate_campaign(
        db,
        user.id,
        name=body.name.strip(),
        objective=body.objective.strip(),
        days=body.durationDays,
        platforms=body.targetPlatforms,
    )
    return {"success": True, "data": _campaign(row)}


@router.post("/campaigns/{campaign_id}/approve-schedule")
def approve_campaign(campaign_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    # Name kept for compatibility. Creates drafts and submits them for approval. Nothing is scheduled.
    created, skipped = library.approve_campaign(db, user.id, campaign_id)
    message = f"Created {created} draft post(s) and submitted them for approval."
    if skipped:
        message += f" {skipped} item(s) had no connected account for their platform and were skipped."
    return {"success": True, "message": message, "draftsCreated": created, "skipped": skipped}


@router.delete("/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    library.delete_campaign(db, user.id, campaign_id)
    return {"success": True, "message": "Campaign deleted", "id": campaign_id}


# --- AI ------------------------------------------------------------------------------------------
@router.post("/ai/generate")
async def ai_generate(body: AIGenerateIn, user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    platform = body.platform if body.platform in PLATFORMS else "INSTAGRAM"
    result = await ai_service.generate_post(
        topic=body.topic,
        platform=platform,
        tone=body.tone,
        audience=body.targetAudience,
        instructions=body.additionalInstructions,
        brand_context=library.brand_context_snippets(db, user.id),
    )
    db.add(
        AIGeneration(
            id=new_id(),
            user_id=user.id,
            prompt=body.topic,
            platform=platform,
            tone=body.tone,
            generated_content=result["primaryContent"],
            source=result["source"],
            model=result.get("model"),
        )
    )
    db.commit()
    return {"success": True, "data": result}


@router.post("/ai/adapt-all")
def ai_adapt(body: AdaptIn, user: User = CurrentUser) -> dict[str, Any]:
    return {"success": True, "data": ai_service.adapt_all_platforms(body.masterContent)}


# --- analytics -----------------------------------------------------------------------------------
@router.get("/analytics")
def analytics(user: User = CurrentUser, db: Session = DbSession) -> dict[str, Any]:
    return {"success": True, "data": library.analytics_summary(db, user.id)}


# --- uploads -------------------------------------------------------------------------------------
@router.get("/upload/presets")
def presets(user: User = CurrentUser) -> dict[str, Any]:
    return {"success": True, "data": media.STOCK_PRESETS}


@router.post("/upload")
async def upload(
    file: UploadFile | None = File(default=None),
    workspace_id: str | None = Form(default=None),
    url: str | None = Form(default=None),
    user: User = CurrentUser,
    db: Session = DbSession,
) -> dict[str, Any]:
    """Upload one image or video into a workspace's media library. The file is owned by the caller.

    A bare external URL is refused: posts may only use library files or stock presets.
    """
    if file is None:
        if url:
            raise AppError(
                "Attach media from your media library instead of a link.",
                code="EXTERNAL_MEDIA_NOT_SUPPORTED",
            )
        raise AppError("No media file provided.", code="NO_FILE")
    if not workspace_id:
        raise AppError("workspace_id is required to store uploads.", code="WORKSPACE_REQUIRED")
    require_member(db, user.id, workspace_id, Role.WRITERS)  # refuse before any storage cost
    data = await file.read()
    content_type = file.content_type or "application/octet-stream"
    media.validate(file.content_type, len(data))
    stored = await media.upload(data, content_type, file.filename or "upload")
    asset = media_library.record_upload(
        db, user_id=user.id, workspace_id=workspace_id, content_type=content_type, stored=stored
    )
    return {"success": True, **stored, "assetId": asset.id, "thumbnailUrl": media_library.thumbnail_url(asset)}
