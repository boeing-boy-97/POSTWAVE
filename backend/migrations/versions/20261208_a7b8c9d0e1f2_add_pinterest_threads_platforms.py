"""Allow PINTEREST and THREADS as social account platforms.

Only the platform CHECK constraint changes. No connector is registered for either platform yet, so
no rows are created by this migration and the API keeps reporting them as not connectable.

Downgrade fails if any account already uses the new values. It never deletes customer accounts.
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "a7b8c9d0e1f2"
down_revision: str | None = "f4a5b6c7d8e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = "('INSTAGRAM','FACEBOOK','LINKEDIN','YOUTUBE','TIKTOK','X','BLUESKY','MASTODON')"
_NEW = "('INSTAGRAM','FACEBOOK','LINKEDIN','YOUTUBE','TIKTOK','X','BLUESKY','MASTODON','PINTEREST','THREADS')"
_NAME = "ck_social_accounts_platform_valid"


def upgrade() -> None:
    op.drop_constraint(op.f(_NAME), "social_accounts", type_="check")
    op.create_check_constraint(op.f(_NAME), "social_accounts", f"platform IN {_NEW}")


def downgrade() -> None:
    bind = op.get_bind()
    in_use = bind.execute(
        text("SELECT count(*) FROM social_accounts WHERE platform IN ('PINTEREST','THREADS')")
    ).scalar_one()
    if in_use:
        raise RuntimeError("Cannot downgrade: PINTEREST or THREADS accounts exist. Remove them first.")
    op.drop_constraint(op.f(_NAME), "social_accounts", type_="check")
    op.create_check_constraint(op.f(_NAME), "social_accounts", f"platform IN {_OLD}")
