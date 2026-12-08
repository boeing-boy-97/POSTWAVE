"""Analytics foundation: metric_snapshots (append-only, provider-sourced, availability-aware).

Revision history is linear: 93dfe1564712 -> ae65df1fa9f8 -> c1a2b3d4e5f6 (RLS) -> d2e3f4a5b6c7.
Tenant isolation: the table is workspace-scoped and gets the same tenant policy as audit_logs.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d2e3f4a5b6c7"
down_revision: str | None = "c1a2b3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "postwave_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE metric_snapshots (
            id VARCHAR(36) NOT NULL PRIMARY KEY,
            workspace_id VARCHAR(36) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            social_account_id VARCHAR(36) NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
            provider VARCHAR(32) NOT NULL,
            provider_account_id VARCHAR(128) NOT NULL,
            provider_post_id VARCHAR(128),
            metric_name VARCHAR(64) NOT NULL,
            metric_value BIGINT,
            availability VARCHAR(16) NOT NULL,
            unavailable_reason VARCHAR(64),
            source_endpoint VARCHAR(255) NOT NULL,
            collected_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT ck_metric_snapshots_value_matches_availability CHECK (
                (availability = 'AVAILABLE' AND metric_value IS NOT NULL AND unavailable_reason IS NULL)
                OR (availability = 'UNAVAILABLE' AND metric_value IS NULL AND unavailable_reason IS NOT NULL)
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_metric_snapshots_account_metric_time "
        "ON metric_snapshots (social_account_id, metric_name, collected_at)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON metric_snapshots TO {ROLE}")
    op.execute("ALTER TABLE metric_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY metric_snapshots_tenant ON metric_snapshots
            USING (app_member_of(workspace_id) OR app_system())
            WITH CHECK (app_member_of(workspace_id) OR app_system());
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS metric_snapshots")
