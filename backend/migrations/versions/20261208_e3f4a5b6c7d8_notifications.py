"""Notification foundation: in-app notifications created by backend events.

Access rules (RLS):
- Read, mark-read, and delete: only the recipient, and only while still a member of the workspace.
- Create: any workspace member or the trusted system. Events raised by one member can notify another.
  No endpoint lets a client create arbitrary notifications.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e3f4a5b6c7d8"
down_revision: str | None = "d2e3f4a5b6c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "postwave_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE notifications (
            id VARCHAR(36) NOT NULL PRIMARY KEY,
            workspace_id VARCHAR(36) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind VARCHAR(64) NOT NULL,
            title VARCHAR(200) NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            entity_type VARCHAR(64) NOT NULL,
            entity_id VARCHAR(64) NOT NULL,
            channel VARCHAR(16) NOT NULL DEFAULT 'in_app',
            created_at TIMESTAMPTZ NOT NULL,
            read_at TIMESTAMPTZ
        )
        """
    )
    op.execute("CREATE INDEX ix_notifications_user_unread ON notifications (user_id, read_at)")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON notifications TO {ROLE}")
    op.execute("ALTER TABLE notifications ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY notifications_select_own ON notifications FOR SELECT
            USING (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)));
        CREATE POLICY notifications_update_own ON notifications FOR UPDATE
            USING (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)))
            WITH CHECK (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)));
        CREATE POLICY notifications_delete_own ON notifications FOR DELETE
            USING (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)));
        CREATE POLICY notifications_insert ON notifications FOR INSERT
            WITH CHECK (app_system() OR app_member_of(workspace_id));
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS notifications")
