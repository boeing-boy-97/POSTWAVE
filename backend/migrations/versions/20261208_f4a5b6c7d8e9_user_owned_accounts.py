"""Per-user ownership of connected social accounts, media on post versions, Instagram publish state.

Ownership
- social_accounts.owner_user_id: the PostWave user who authorized the connection. Only this user can
  view, publish through, reconnect, or disconnect the account. Workspace roles do not override it.
- Backfill: owner_user_id = connected_by_id where that value is known.
- Accounts with no known connector stay with owner_user_id NULL and ownership_resolution_required TRUE.
  Nobody can use them until the real owner proves control by completing the official OAuth flow for
  that same external account. They are never assigned to a workspace admin automatically.
- The unique identity (workspace_id, platform, provider_account_id) is unchanged, so one external
  account has exactly one owner inside a workspace.

Row-level security
- social_accounts: visible and writable only to the owner, while still a member of the workspace.
- oauth_states: visible only to the user who started the authorization.
- publishing_jobs: visible only to the owner of the target account.
- Trusted system paths (sign-in, OAuth callback, publishing worker) are unchanged.

Other additions
- content_versions.media_url / media_type: one optional public image or video per post version.
- publishing_jobs.provider_container_id: Instagram media container, reused on retry so a publish is never
  created twice.
- publishing_attempts outcome PROCESSING: a container still processing, which is not a failure.

Downgrade reverses every step. Rows with PROCESSING outcomes are converted to TRANSIENT_ERROR first.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f4a5b6c7d8e9"
down_revision: str | None = "e3f4a5b6c7d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- ownership -----------------------------------------------------------------------------
    op.execute(
        """
        ALTER TABLE social_accounts
            ADD COLUMN owner_user_id VARCHAR(36) NULL REFERENCES users(id) ON DELETE SET NULL,
            ADD COLUMN account_type VARCHAR(32) NULL,
            ADD COLUMN ownership_resolution_required BOOLEAN NOT NULL DEFAULT FALSE
        """
    )
    op.execute("CREATE INDEX ix_social_accounts_owner_user_id ON social_accounts (owner_user_id)")
    op.execute("UPDATE social_accounts SET owner_user_id = connected_by_id WHERE connected_by_id IS NOT NULL")
    op.execute("UPDATE social_accounts SET ownership_resolution_required = TRUE WHERE owner_user_id IS NULL")

    # --- media on post versions ----------------------------------------------------------------
    op.execute(
        """
        ALTER TABLE content_versions
            ADD COLUMN media_url TEXT NULL,
            ADD COLUMN media_type VARCHAR(16) NULL,
            ADD CONSTRAINT ck_content_versions_media_type_valid
                CHECK (media_type IS NULL OR media_type IN ('IMAGE', 'VIDEO')),
            ADD CONSTRAINT ck_content_versions_media_pair
                CHECK ((media_url IS NULL) = (media_type IS NULL))
        """
    )

    # --- publishing state ----------------------------------------------------------------------
    op.execute("ALTER TABLE publishing_jobs ADD COLUMN provider_container_id VARCHAR(255) NULL")
    op.execute("ALTER TABLE publishing_attempts DROP CONSTRAINT ck_publishing_attempts_outcome_valid")
    op.execute(
        """
        ALTER TABLE publishing_attempts ADD CONSTRAINT ck_publishing_attempts_outcome_valid
            CHECK (outcome IS NULL OR outcome IN ('SUCCESS','TRANSIENT_ERROR','RATE_LIMITED','AUTH_ERROR',
                'REJECTED','AMBIGUOUS','RECONCILED_FOUND','RECONCILED_ABSENT','RECONCILE_ERROR','CANCELLED',
                'MANUALLY_RESOLVED','PROCESSING'))
        """
    )

    # --- row-level security: owner-scoped policies ---------------------------------------------
    op.execute("DROP POLICY IF EXISTS social_accounts_tenant ON social_accounts")
    op.execute(
        """
        CREATE POLICY social_accounts_owner ON social_accounts
            USING (app_system() OR (owner_user_id = app_user() AND app_member_of(workspace_id)))
            WITH CHECK (app_system() OR (owner_user_id = app_user() AND app_member_of(workspace_id)))
        """
    )
    op.execute("DROP POLICY IF EXISTS oauth_states_tenant ON oauth_states")
    op.execute(
        """
        CREATE POLICY oauth_states_owner ON oauth_states
            USING (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)))
            WITH CHECK (app_system() OR (user_id = app_user() AND app_member_of(workspace_id)))
        """
    )
    op.execute("DROP POLICY IF EXISTS publishing_jobs_tenant ON publishing_jobs")
    op.execute(
        """
        CREATE POLICY publishing_jobs_owner ON publishing_jobs
            USING (
                app_system() OR (
                    app_member_of(workspace_id)
                    AND EXISTS (
                        SELECT 1 FROM social_accounts a
                        WHERE a.id = social_account_id AND a.owner_user_id = app_user()
                    )
                )
            )
            WITH CHECK (
                app_system() OR (
                    app_member_of(workspace_id)
                    AND EXISTS (
                        SELECT 1 FROM social_accounts a
                        WHERE a.id = social_account_id AND a.owner_user_id = app_user()
                    )
                )
            )
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS publishing_jobs_owner ON publishing_jobs")
    op.execute(
        """
        CREATE POLICY publishing_jobs_tenant ON publishing_jobs
            USING (app_system() OR app_member_of(workspace_id))
            WITH CHECK (app_system() OR app_member_of(workspace_id))
        """
    )
    op.execute("DROP POLICY IF EXISTS oauth_states_owner ON oauth_states")
    op.execute(
        """
        CREATE POLICY oauth_states_tenant ON oauth_states
            USING (app_system() OR app_member_of(workspace_id))
            WITH CHECK (app_system() OR app_member_of(workspace_id))
        """
    )
    op.execute("DROP POLICY IF EXISTS social_accounts_owner ON social_accounts")
    op.execute(
        """
        CREATE POLICY social_accounts_tenant ON social_accounts
            USING (app_system() OR app_member_of(workspace_id))
            WITH CHECK (app_system() OR app_member_of(workspace_id))
        """
    )

    op.execute("UPDATE publishing_attempts SET outcome = 'TRANSIENT_ERROR' WHERE outcome = 'PROCESSING'")
    op.execute("ALTER TABLE publishing_attempts DROP CONSTRAINT ck_publishing_attempts_outcome_valid")
    op.execute(
        """
        ALTER TABLE publishing_attempts ADD CONSTRAINT ck_publishing_attempts_outcome_valid
            CHECK (outcome IS NULL OR outcome IN ('SUCCESS','TRANSIENT_ERROR','RATE_LIMITED','AUTH_ERROR',
                'REJECTED','AMBIGUOUS','RECONCILED_FOUND','RECONCILED_ABSENT','RECONCILE_ERROR','CANCELLED',
                'MANUALLY_RESOLVED'))
        """
    )
    op.execute("ALTER TABLE publishing_jobs DROP COLUMN IF EXISTS provider_container_id")
    op.execute(
        """
        ALTER TABLE content_versions
            DROP CONSTRAINT IF EXISTS ck_content_versions_media_pair,
            DROP CONSTRAINT IF EXISTS ck_content_versions_media_type_valid,
            DROP COLUMN IF EXISTS media_type,
            DROP COLUMN IF EXISTS media_url
        """
    )
    op.execute("DROP INDEX IF EXISTS ix_social_accounts_owner_user_id")
    op.execute(
        """
        ALTER TABLE social_accounts
            DROP COLUMN IF EXISTS ownership_resolution_required,
            DROP COLUMN IF EXISTS account_type,
            DROP COLUMN IF EXISTS owner_user_id
        """
    )
