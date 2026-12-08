"""Media library: per-user uploads recorded per workspace.

Access rules (RLS): a row is visible and writable only to the user who uploaded it, and only while
that user is still a member of the workspace. Trusted system paths (publishing worker) may read.
Deleting is a soft delete (deleted_at). Cloudinary objects are not purged by this migration.

Downgrade drops the table. Uploaded files remain in Cloudinary.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "postwave_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE media_assets (
            id VARCHAR(36) NOT NULL PRIMARY KEY,
            workspace_id VARCHAR(36) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            owner_user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            public_id VARCHAR(255) NOT NULL,
            resource_type VARCHAR(16) NOT NULL CHECK (resource_type IN ('image', 'video')),
            url VARCHAR(2048) NOT NULL,
            content_type VARCHAR(100) NOT NULL,
            bytes INTEGER NOT NULL,
            width INTEGER,
            height INTEGER,
            duration_seconds DOUBLE PRECISION,
            created_at TIMESTAMPTZ NOT NULL,
            deleted_at TIMESTAMPTZ,
            CONSTRAINT uq_media_assets_public_id UNIQUE (workspace_id, public_id)
        )
        """
    )
    op.execute("CREATE INDEX ix_media_assets_owner ON media_assets (workspace_id, owner_user_id)")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON media_assets TO {ROLE}")
    op.execute("ALTER TABLE media_assets ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY media_assets_owner ON media_assets
            USING (app_system() OR (owner_user_id = app_user() AND app_member_of(workspace_id)))
            WITH CHECK (app_system() OR (owner_user_id = app_user() AND app_member_of(workspace_id)))
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS media_assets")
