"""Per-user content library: brand documents, templates, campaigns and AI generation records.

These are owned by a user (as in the previous API). Anything that reaches publishing goes through
ContentPost in a workspace, where approval is required.
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.base import TimestampMixin, new_id

BRAND_DOC_TYPES = ("GUIDELINE", "PRODUCT_SPEC", "FAQ", "WEBSITE", "TOP_POST")
CAMPAIGN_STATUSES = ("ACTIVE", "AWAITING_APPROVAL", "COMPLETED")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


class BrandDocument(Base, TimestampMixin):
    __tablename__ = "brand_documents"
    __table_args__ = (CheckConstraint(_in_list("doc_type", BRAND_DOC_TYPES), name="doc_type_valid"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False, default="GUIDELINE")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")


class Template(Base, TimestampMixin):
    __tablename__ = "templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    media_urls_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    platforms_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")


class Campaign(Base, TimestampMixin):
    __tablename__ = "campaigns"
    __table_args__ = (CheckConstraint(_in_list("status", CAMPAIGN_STATUSES), name="status_valid"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    duration_days: Mapped[int] = mapped_column(nullable=False, default=7)
    target_platforms_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    sequence_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE")
    # Source of the sequence text: "ai" (provider) or "template" (labelled rules output).
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="template")


class AIGeneration(Base, TimestampMixin):
    __tablename__ = "ai_generations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    tone: Mapped[str] = mapped_column(String(120), nullable=False)
    generated_content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
