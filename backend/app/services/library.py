"""Per-user content library: brand knowledge, templates, campaigns, and real-only analytics."""

from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, PostStatus
from app.models import (
    BrandDocument,
    Campaign,
    ContentPost,
    SocialAccount,
    Template,
    User,
    WorkspaceMember,
)
from app.models.base import new_id
from app.services import approvals, content
from app.services.audit import record
from app.services.workspaces import primary_workspace_id

DEFAULT_BRAND_VOICE = "Professional, clear, insightful, and engaging"

CAMPAIGN_THEMES = [
    ("Launch Announcement", "The big reveal and mission hook"),
    ("Problem and friction", "Why the traditional approach is slowing teams down"),
    ("Feature deep-dive", "How the approach works in practice"),
    ("Educational value", "Three practical frameworks you can apply today"),
    ("Social proof", "A real customer story (add your own before publishing)"),
    ("Community FAQ", "Answering the common questions"),
    ("Call to action", "Your next step"),
]


# --- brand --------------------------------------------------------------------------------------
def brand_voice(db: Session, user_id: str) -> str:
    user = db.get(User, user_id)
    return user.brand_voice if user and user.brand_voice else DEFAULT_BRAND_VOICE


def list_brand_docs(db: Session, user_id: str) -> list[BrandDocument]:
    return list(
        db.scalars(
            select(BrandDocument).where(BrandDocument.user_id == user_id).order_by(BrandDocument.updated_at.desc())
        )
    )


def create_brand_doc(
    db: Session, user_id: str, *, title: str, doc_type: str, body: str, summary: str | None, tags: list[str]
) -> BrandDocument:
    doc = BrandDocument(
        id=new_id(),
        user_id=user_id,
        title=title,
        doc_type=doc_type,
        content=body,
        summary=(summary or "").strip() or (body[:150] + "..."),
        tags_json=json.dumps(tags[:20]),
    )
    db.add(doc)
    db.commit()
    return doc


def set_brand_voice(db: Session, user_id: str, value: str) -> str:
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("Account not found.")
    user.brand_voice = value
    db.commit()
    return value


def delete_brand_doc(db: Session, user_id: str, doc_id: str) -> None:
    doc = db.scalar(select(BrandDocument).where(BrandDocument.id == doc_id, BrandDocument.user_id == user_id))
    if doc is None:
        raise NotFound("Document not found or access denied.")
    db.delete(doc)
    db.commit()


def brand_context_snippets(db: Session, user_id: str, limit: int = 3) -> list[str]:
    docs = db.scalars(
        select(BrandDocument)
        .where(BrandDocument.user_id == user_id)
        .order_by(BrandDocument.updated_at.desc())
        .limit(limit)
    ).all()
    return [f"[{d.title}]: {d.content[:300]}" for d in docs]


# --- templates ----------------------------------------------------------------------------------
def list_templates(db: Session, user_id: str) -> list[Template]:
    return list(db.scalars(select(Template).where(Template.user_id == user_id).order_by(Template.updated_at.desc())))


def create_template(
    db: Session, user_id: str, *, title: str, body: str, media_urls: list[str], platforms: list[str]
) -> Template:
    row = Template(
        id=new_id(),
        user_id=user_id,
        title=title,
        content=body,
        media_urls_json=json.dumps(media_urls[:20]),
        platforms_json=json.dumps(platforms[:20]),
    )
    db.add(row)
    db.commit()
    return row


def delete_template(db: Session, user_id: str, template_id: str) -> None:
    row = db.scalar(select(Template).where(Template.id == template_id, Template.user_id == user_id))
    if row is None:
        raise NotFound("Template not found or access denied.")
    db.delete(row)
    db.commit()


# --- campaigns ----------------------------------------------------------------------------------
def build_sequence(name: str, objective: str, days: int, platforms: list[str]) -> list[dict[str, object]]:
    """Template sequence. Planned dates are suggestions only; nothing is scheduled by this step."""
    start = utcnow().replace(hour=10, minute=0, second=0, microsecond=0)
    sequence: list[dict[str, object]] = []
    for index in range(min(days, len(CAMPAIGN_THEMES))):
        kind, angle = CAMPAIGN_THEMES[index]
        planned = start + timedelta(days=index + 1)
        sequence.append(
            {
                "day": index + 1,
                "type": kind,
                "title": angle,
                "plannedAt": planned.isoformat(),
                "targetPlatforms": platforms,
                "masterContent": f"[Day {index + 1}: {kind}] {name}: {angle}.\n\nFocus: {objective}.",
            }
        )
    return sequence


def generate_campaign(
    db: Session, user_id: str, *, name: str, objective: str, days: int, platforms: list[str]
) -> Campaign:
    sequence = build_sequence(name, objective, days, platforms)
    row = Campaign(
        id=new_id(),
        user_id=user_id,
        name=name,
        objective=objective,
        duration_days=days,
        target_platforms_json=json.dumps(platforms),
        sequence_json=json.dumps(sequence),
        status="ACTIVE",
        source="template",
    )
    db.add(row)
    db.commit()
    return row


def list_campaigns(db: Session, user_id: str) -> list[Campaign]:
    return list(db.scalars(select(Campaign).where(Campaign.user_id == user_id).order_by(Campaign.created_at.desc())))


def _campaign(db: Session, user_id: str, campaign_id: str) -> Campaign:
    row = db.scalar(select(Campaign).where(Campaign.id == campaign_id, Campaign.user_id == user_id))
    if row is None:
        raise NotFound("Campaign not found or access denied.")
    return row


def approve_campaign(db: Session, user_id: str, campaign_id: str) -> tuple[int, int]:
    """Create one draft per sequence item and submit each for approval. Returns (created, skipped).

    Nothing is scheduled here. Each post still needs an approver, and scheduling happens afterwards
    through the normal approval workflow.
    """
    campaign = _campaign(db, user_id, campaign_id)
    if campaign.status != "ACTIVE":
        raise Conflict("This campaign has already been submitted for approval.", code="CAMPAIGN_NOT_ACTIVE")

    workspace_id = primary_workspace_id(db, user_id)
    accounts = db.scalars(
        select(SocialAccount).where(
            SocialAccount.workspace_id == workspace_id, SocialAccount.status == AccountStatus.CONNECTED
        )
    ).all()
    if not accounts:
        raise Unprocessable("No connected social accounts to publish this campaign to.", code="NO_ACCOUNTS")

    sequence = json.loads(campaign.sequence_json or "[]")
    plan: list[tuple[str, list[str]]] = []
    skipped = 0
    for item in sequence:
        wanted = set(item.get("targetPlatforms") or [])
        matched = [a.id for a in accounts if a.platform in wanted]
        if matched:
            plan.append((str(item["masterContent"]), matched))
        else:
            skipped += 1
    if not plan:
        raise Unprocessable(
            "None of the campaign's platforms has a connected account. Connect one first.",
            code="NO_MATCHING_ACCOUNTS",
        )

    created = 0
    for body, account_ids in plan:
        post = content.create_post(
            db, user_id=user_id, workspace_id=workspace_id, body=body, account_ids=account_ids, timezone="UTC"
        )
        approvals.submit(db, user_id=user_id, workspace_id=workspace_id, post_id=post.id)
        created += 1

    campaign = _campaign(db, user_id, campaign_id)
    campaign.status = "AWAITING_APPROVAL"
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="campaign.submitted",
        entity_type="campaign",
        entity_id=campaign.id,
        metadata={"drafts": created, "skipped": skipped},
    )
    db.commit()
    return created, skipped


def delete_campaign(db: Session, user_id: str, campaign_id: str) -> None:
    row = _campaign(db, user_id, campaign_id)
    db.delete(row)
    db.commit()


# --- analytics (real data only) -----------------------------------------------------------------
def analytics_summary(db: Session, user_id: str) -> dict[str, object]:
    """Counts come from real posts. Engagement metrics stay null until provider data exists (Stage 3)."""
    membership_ids = db.scalars(select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user_id)).all()
    counts: dict[str, int] = {}
    if membership_ids:
        rows = db.execute(
            select(ContentPost.status, func.count())
            .where(ContentPost.workspace_id.in_(membership_ids))
            .group_by(ContentPost.status)
        ).all()
        counts = {str(status): int(n) for status, n in rows}
    connected = (
        db.scalar(
            select(func.count())
            .select_from(SocialAccount)
            .where(SocialAccount.workspace_id.in_(membership_ids), SocialAccount.status == AccountStatus.CONNECTED)
        )
        if membership_ids
        else 0
    )
    total = sum(counts.values())
    return {
        "totalPosts": total,
        "scheduledCount": counts.get(PostStatus.SCHEDULED, 0),
        "publishedCount": counts.get(PostStatus.PUBLISHED, 0),
        "draftCount": counts.get(PostStatus.DRAFT, 0),
        "pendingApprovalCount": counts.get(PostStatus.PENDING_APPROVAL, 0),
        "failedCount": counts.get(PostStatus.FAILED, 0),
        "connectedAccountsCount": int(connected or 0),
        "metricsAvailable": False,
        "metricsNote": "Engagement metrics appear after provider analytics are connected (Stage 3).",
        "totalImpressions": None,
        "totalReach": None,
        "totalLikes": None,
        "totalComments": None,
        "totalShares": None,
        "averageEngagementRate": None,
        "weeklyTrend": [],
        "topPosts": [],
    }
