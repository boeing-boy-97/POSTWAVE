"""Per-platform captions on post versions.

content_versions.platform_bodies holds an optional JSON object mapping a platform to its caption. A
destination uses its own caption when present, otherwise the version body. Existing versions keep NULL,
so their behaviour does not change.

Downgrade drops the column. Any per-platform captions are lost, and destinations revert to the version body.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d0e1f2a3b4c5"
down_revision: str | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE content_versions ADD COLUMN platform_bodies TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE content_versions DROP COLUMN IF EXISTS platform_bodies")
