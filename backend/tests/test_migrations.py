"""Migration tests. The RLS revision must be reversible, and the schema must match the models."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.database.session import get_engine

BACKEND = Path(__file__).resolve().parents[1]
HEAD_REVISION = "f4a5b6c7d8e9"
RLS_REVISION = "c1a2b3d4e5f6"
PRE_RLS = "ae65df1fa9f8"


def _config() -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    return cfg


def _policy_count() -> int:
    with get_engine().connect() as conn:
        return conn.execute(text("SELECT count(*) FROM pg_policies WHERE schemaname = 'public'")).scalar_one()


def test_single_head_and_linear_history():
    heads = ScriptDirectory.from_config(_config()).get_heads()
    assert heads == [HEAD_REVISION]


def test_rls_is_enabled_on_every_tenant_table_after_upgrade():
    with get_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT relname FROM pg_class "
                    "WHERE relrowsecurity AND relkind = 'r' AND relnamespace = 'public'::regnamespace"
                )
            )
            .scalars()
            .all()
        )
    expected = {
        "users",
        "workspaces",
        "workspace_members",
        "audit_logs",
        "content_posts",
        "content_versions",
        "approval_requests",
        "social_accounts",
        "oauth_tokens",
        "oauth_states",
        "publishing_jobs",
        "publishing_attempts",
        "brand_documents",
        "templates",
        "campaigns",
        "ai_generations",
        "metric_snapshots",
        "notifications",
    }
    assert expected <= set(rows)


def test_downgrade_then_upgrade_round_trips_cleanly():
    cfg = _config()
    command.downgrade(cfg, PRE_RLS)
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM pg_policies WHERE schemaname = 'public'")).scalar_one() == 0
    command.upgrade(cfg, "head")
    assert _policy_count() > 0
