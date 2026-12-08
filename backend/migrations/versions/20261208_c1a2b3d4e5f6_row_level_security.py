"""Row-level security for tenant data.

Design
- The application connects with a privileged owner role (it creates and migrates the schema). Each
  transaction switches to `postwave_app`, a NOBYPASSRLS role, so policies always apply to requests.
- Per-transaction settings identify the caller:
    app.user_id  the authenticated user (set after the bearer token is verified)
    app.system   'on' only for trusted server paths: sign-up/sign-in, the OAuth callback (state-validated)
                 and the publishing worker. Nothing else sets it.
- No setting means no rows. The default is closed.
- Membership checks run in SECURITY DEFINER helpers, so policies on workspace_members do not recurse.

Tables without a workspace_id column are protected through their parent (EXISTS subqueries).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c1a2b3d4e5f6"
down_revision: str | None = "ae65df1fa9f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "postwave_app"

WORKSPACE_SCOPED = (
    "audit_logs",
    "content_posts",
    "oauth_states",
    "social_accounts",
    "publishing_jobs",
)
POST_CHILDREN = ("content_versions", "approval_requests")
USER_SCOPED = ("brand_documents", "templates", "campaigns", "ai_generations")


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN NOBYPASSRLS;
            END IF;
        END $$;
        """
    )
    # The migrating role must be able to switch into the restricted role at runtime.
    op.execute(f"GRANT {ROLE} TO CURRENT_USER")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {ROLE}")

    # Session helpers. Settings are read with missing_ok so an unset value is simply empty.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION app_user() RETURNS text
            LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.user_id', true), '') $$;

        CREATE OR REPLACE FUNCTION app_system() RETURNS boolean
            LANGUAGE sql STABLE AS $$ SELECT coalesce(current_setting('app.system', true), '') = 'on' $$;

        CREATE OR REPLACE FUNCTION app_member_of(ws text) RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
                SELECT EXISTS (
                    SELECT 1 FROM workspace_members m
                    WHERE m.workspace_id = ws AND m.user_id = app_user()
                )
            $$;

        CREATE OR REPLACE FUNCTION app_is_owner(ws text) RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
                SELECT EXISTS (
                    SELECT 1 FROM workspace_members m
                    WHERE m.workspace_id = ws AND m.user_id = app_user() AND m.role = 'owner'
                )
            $$;
        """
    )
    for fn in ("app_user()", "app_system()", "app_member_of(text)", "app_is_owner(text)"):
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {ROLE}")

    # users: a person sees and edits only their own row. Sign-up creates rows as the system.
    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY users_self_select ON users FOR SELECT
            USING (id = app_user() OR app_system());
        CREATE POLICY users_self_update ON users FOR UPDATE
            USING (id = app_user() OR app_system()) WITH CHECK (id = app_user() OR app_system());
        CREATE POLICY users_insert ON users FOR INSERT
            WITH CHECK (app_system());
        """
    )

    # workspaces: members see their workspaces; the creator can see the workspace they just created.
    op.execute("ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY workspaces_select ON workspaces FOR SELECT
            USING (app_member_of(id) OR created_by_id = app_user() OR app_system());
        CREATE POLICY workspaces_insert ON workspaces FOR INSERT
            WITH CHECK (created_by_id = app_user() OR app_system());
        CREATE POLICY workspaces_update ON workspaces FOR UPDATE
            USING (app_is_owner(id) OR app_system()) WITH CHECK (app_is_owner(id) OR app_system());
        CREATE POLICY workspaces_delete ON workspaces FOR DELETE
            USING (app_is_owner(id) OR app_system());
        """
    )

    # workspace_members: members see the roster of their workspaces, and their own rows.
    # Only owners change membership. A user may add themselves as owner of a workspace they created.
    op.execute("ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY members_select ON workspace_members FOR SELECT
            USING (user_id = app_user() OR app_member_of(workspace_id) OR app_system());
        CREATE POLICY members_insert ON workspace_members FOR INSERT
            WITH CHECK (
                app_system()
                OR app_is_owner(workspace_id)
                OR (
                    user_id = app_user()
                    AND role = 'owner'
                    AND EXISTS (
                        SELECT 1 FROM workspaces w
                        WHERE w.id = workspace_id AND w.created_by_id = app_user()
                    )
                )
            );
        CREATE POLICY members_update ON workspace_members FOR UPDATE
            USING (app_is_owner(workspace_id) OR app_system())
            WITH CHECK (app_is_owner(workspace_id) OR app_system());
        CREATE POLICY members_delete ON workspace_members FOR DELETE
            USING (app_is_owner(workspace_id) OR app_system());
        """
    )

    for table in WORKSPACE_SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant ON {table}
                USING (app_member_of(workspace_id) OR app_system())
                WITH CHECK (app_member_of(workspace_id) OR app_system());
            """
        )

    # Child rows: visible and writable exactly when their parent is visible through its own policy.
    op.execute("ALTER TABLE content_versions ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY content_versions_tenant ON content_versions
            USING (app_system() OR EXISTS (SELECT 1 FROM content_posts p WHERE p.id = post_id))
            WITH CHECK (app_system() OR EXISTS (SELECT 1 FROM content_posts p WHERE p.id = post_id));
        """
    )
    op.execute("ALTER TABLE approval_requests ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY approval_requests_tenant ON approval_requests
            USING (app_system() OR EXISTS (SELECT 1 FROM content_posts p WHERE p.id = post_id))
            WITH CHECK (app_system() OR EXISTS (SELECT 1 FROM content_posts p WHERE p.id = post_id));
        """
    )
    op.execute("ALTER TABLE publishing_attempts ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY publishing_attempts_tenant ON publishing_attempts
            USING (app_system() OR EXISTS (SELECT 1 FROM publishing_jobs j WHERE j.id = job_id))
            WITH CHECK (app_system() OR EXISTS (SELECT 1 FROM publishing_jobs j WHERE j.id = job_id));
        """
    )
    op.execute("ALTER TABLE oauth_tokens ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY oauth_tokens_tenant ON oauth_tokens
            USING (app_system() OR EXISTS (SELECT 1 FROM social_accounts a WHERE a.id = social_account_id))
            WITH CHECK (app_system() OR EXISTS (SELECT 1 FROM social_accounts a WHERE a.id = social_account_id));
        """
    )

    # Per-user library tables.
    for table in USER_SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_owner ON {table}
                USING (user_id = app_user() OR app_system())
                WITH CHECK (user_id = app_user() OR app_system());
            """
        )


def downgrade() -> None:
    for table in (
        "users",
        "workspaces",
        "workspace_members",
        *WORKSPACE_SCOPED,
        *POST_CHILDREN,
        "publishing_attempts",
        "oauth_tokens",
        *USER_SCOPED,
    ):
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            DO $$
            DECLARE p record;
            BEGIN
                FOR p IN SELECT policyname FROM pg_policies WHERE tablename = '{table}' AND schemaname = 'public' LOOP
                    EXECUTE format('DROP POLICY IF EXISTS %I ON {table}', p.policyname);
                END LOOP;
            END $$;
            """
        )
    op.execute(
        """
        DROP FUNCTION IF EXISTS app_is_owner(text);
        DROP FUNCTION IF EXISTS app_member_of(text);
        DROP FUNCTION IF EXISTS app_system();
        DROP FUNCTION IF EXISTS app_user();
        """
    )
    # The role is cluster-wide and may be used by other databases, so it is intentionally left in place.
