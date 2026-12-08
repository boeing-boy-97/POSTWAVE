import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utcnow


def new_id() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    # Python-side defaults keep the attributes populated after flush (sessions do not expire on
    # commit). Server defaults remain as a backstop for rows written outside the ORM.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
