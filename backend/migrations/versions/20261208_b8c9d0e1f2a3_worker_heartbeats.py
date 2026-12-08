"""Publishing worker heartbeat. One row per worker process, no tenant data.

Used only by GET /api/health/worker so that a stopped worker is visible. The table holds a worker id
and a timestamp. It has no customer content and no credentials. The app role may read and write it.
Downgrade drops the table and loses heartbeat history only.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b8c9d0e1f2a3"
down_revision: str | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "postwave_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE worker_heartbeats (
            worker_id VARCHAR(64) NOT NULL PRIMARY KEY,
            last_seen_at TIMESTAMPTZ NOT NULL
        )
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON worker_heartbeats TO {ROLE}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS worker_heartbeats")
