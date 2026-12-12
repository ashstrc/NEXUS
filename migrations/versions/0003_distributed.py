"""Add distributed execution state alongside reference history."""

from alembic import op

revision = "0003_distributed"
down_revision = "0002_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE distributed_runs (
            id uuid PRIMARY KEY,
            version_id uuid NOT NULL REFERENCES workflow_versions (id),
            idempotency_key text NOT NULL UNIQUE
                CHECK (idempotency_key ~ '^[A-Za-z0-9_.-]{1,64}$'),
            status text NOT NULL DEFAULT 'queued',
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            reconcile_at timestamptz DEFAULT clock_timestamp(),
            started_at timestamptz,
            finished_at timestamptz,
            CHECK (
                (status = 'queued' AND started_at IS NULL AND finished_at IS NULL AND reconcile_at IS NOT NULL)
                OR (status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL AND reconcile_at IS NOT NULL)
                OR (status IN ('succeeded', 'failed') AND started_at IS NOT NULL
                    AND finished_at IS NOT NULL AND reconcile_at IS NULL)
            ),
            CHECK (started_at >= created_at),
            CHECK (finished_at >= started_at)
        )
    """)
    op.execute("""
        CREATE INDEX distributed_runs_reconcile_idx ON distributed_runs (reconcile_at, id)
        WHERE reconcile_at IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX distributed_runs_active_idx ON distributed_runs (created_at, id)
        WHERE status IN ('queued', 'running')
    """)
    op.create_index("distributed_runs_version_idx", "distributed_runs", ["version_id"])
    op.execute("""
        CREATE TABLE distributed_tasks (
            run_id uuid NOT NULL REFERENCES distributed_runs (id),
            position smallint NOT NULL CHECK (position BETWEEN 0 AND 63),
            task_id text NOT NULL CHECK (task_id ~ '^[a-z][a-z0-9_-]{0,63}$'),
            depends_on text[] NOT NULL CHECK (cardinality(depends_on) <= 16),
            status text NOT NULL DEFAULT 'pending',
            worker_id uuid,
            claim_token uuid UNIQUE,
            claim_deadline timestamptz,
            ready_at timestamptz,
            started_at timestamptz,
            finished_at timestamptz,
            output json CHECK (octet_length(output::text) <= 8192),
            error_code text,
            PRIMARY KEY (run_id, position),
            UNIQUE (run_id, task_id),
            CHECK (
                (status IN ('running', 'succeeded', 'failed') AND worker_id IS NOT NULL
                    AND claim_token IS NOT NULL AND claim_deadline IS NOT NULL AND started_at IS NOT NULL)
                OR (status IN ('pending', 'ready', 'skipped') AND worker_id IS NULL
                    AND claim_token IS NULL AND claim_deadline IS NULL AND started_at IS NULL)
            ),
            CHECK ((ready_at IS NOT NULL) = (status IN ('ready', 'running', 'succeeded', 'failed'))),
            CHECK ((finished_at IS NOT NULL) = (status IN ('succeeded', 'failed', 'skipped'))),
            CHECK (started_at >= ready_at),
            CHECK (finished_at >= started_at),
            CHECK (claim_deadline > started_at),
            CHECK (
                (status = 'succeeded' AND output IS NOT NULL AND error_code IS NULL)
                OR (status = 'failed' AND output IS NULL AND error_code IS NOT NULL
                    AND error_code IN ('synthetic_failure', 'result_limit', 'worker_lost'))
                OR (status = 'skipped' AND output IS NULL AND error_code IS NOT NULL
                    AND error_code = 'dependency_failed')
                OR (status IN ('pending', 'ready', 'running') AND output IS NULL AND error_code IS NULL)
            )
        )
    """)
    op.execute("""
        CREATE INDEX distributed_tasks_ready_idx ON distributed_tasks (run_id, position)
        WHERE status = 'ready'
    """)


def downgrade() -> None:
    raise RuntimeError("M2 downgrade would discard distributed execution history")
