"""Extend distributed execution with durable attempts and cancellation."""

from alembic import op

revision = "0004_attempts"
down_revision = "0003_distributed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE distributed_runs
            ADD COLUMN max_attempts smallint NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 5),
            ADD COLUMN attempt_timeout_seconds smallint NOT NULL DEFAULT 60
                CHECK (attempt_timeout_seconds BETWEEN 1 AND 120),
            ADD COLUMN retry_synthetic_failure boolean NOT NULL DEFAULT false,
            ADD COLUMN cancelled_at timestamptz,
            DROP CONSTRAINT distributed_runs_check,
            ADD CONSTRAINT distributed_runs_lifecycle CHECK (
                (status = 'queued' AND started_at IS NULL AND finished_at IS NULL AND reconcile_at IS NOT NULL
                    AND cancelled_at IS NULL)
                OR (status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL AND reconcile_at IS NOT NULL
                    AND cancelled_at IS NULL)
                OR (status IN ('succeeded', 'failed') AND started_at IS NOT NULL AND finished_at IS NOT NULL
                    AND reconcile_at IS NULL AND cancelled_at IS NULL)
                OR (status = 'cancelled' AND cancelled_at IS NOT NULL AND finished_at IS NOT NULL AND cancelled_at = finished_at
                    AND cancelled_at >= created_at AND reconcile_at IS NULL)
            )
    """)
    op.execute("""
        ALTER TABLE distributed_tasks
            ADD COLUMN attempt_count smallint NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 5),
            ADD COLUMN next_eligible_at timestamptz
    """)
    op.execute(
        "UPDATE distributed_tasks SET attempt_count = 1 WHERE claim_token IS NOT NULL"
    )
    op.execute("""
        ALTER TABLE distributed_tasks
            DROP CONSTRAINT distributed_tasks_check,
            DROP CONSTRAINT distributed_tasks_check1,
            DROP CONSTRAINT distributed_tasks_check2,
            DROP CONSTRAINT distributed_tasks_check6,
            ADD CONSTRAINT distributed_tasks_ownership CHECK (
                (attempt_count > 0 AND worker_id IS NOT NULL AND claim_token IS NOT NULL
                    AND claim_deadline IS NOT NULL AND started_at IS NOT NULL AND ready_at IS NOT NULL
                    AND status IN ('ready', 'running', 'retry_wait', 'succeeded', 'failed', 'cancelled'))
                OR (attempt_count = 0 AND worker_id IS NULL AND claim_token IS NULL
                    AND claim_deadline IS NULL AND started_at IS NULL
                    AND status IN ('pending', 'ready', 'skipped', 'cancelled'))
            ),
            ADD CONSTRAINT distributed_tasks_lifecycle CHECK (
                ((finished_at IS NOT NULL) = (status IN ('succeeded', 'failed', 'skipped', 'cancelled')))
                AND ((next_eligible_at IS NOT NULL) = (status = 'retry_wait'))
                AND (status <> 'ready' OR ready_at IS NOT NULL)
            ),
            ADD CONSTRAINT distributed_tasks_result CHECK (
                (status = 'succeeded' AND output IS NOT NULL AND error_code IS NULL)
                OR (status = 'failed' AND output IS NULL AND error_code IS NOT NULL
                    AND error_code IN ('worker_lost', 'execution_timeout', 'synthetic_failure', 'result_limit'))
                OR (status = 'skipped' AND output IS NULL AND error_code IS NOT NULL AND error_code = 'dependency_failed')
                OR (status = 'cancelled' AND output IS NULL AND error_code IS NOT NULL AND error_code = 'cancelled')
                OR (status IN ('pending', 'ready', 'running', 'retry_wait') AND output IS NULL AND error_code IS NULL)
            )
    """)
    op.execute("""
        CREATE TABLE distributed_attempts (
            run_id uuid NOT NULL,
            position smallint NOT NULL,
            number smallint NOT NULL CHECK (number BETWEEN 1 AND 5),
            worker_id uuid NOT NULL,
            claim_token uuid NOT NULL UNIQUE,
            status text NOT NULL,
            started_at timestamptz NOT NULL,
            lease_expires_at timestamptz NOT NULL CHECK (lease_expires_at > started_at),
            execution_deadline timestamptz CHECK (execution_deadline >= lease_expires_at),
            heartbeat_at timestamptz CHECK (heartbeat_at >= started_at AND heartbeat_at < lease_expires_at),
            finished_at timestamptz CHECK (finished_at >= started_at),
            retry_at timestamptz CHECK (retry_at > finished_at),
            error_code text,
            PRIMARY KEY (run_id, position, number),
            FOREIGN KEY (run_id, position) REFERENCES distributed_tasks (run_id, position),
            CHECK (
                (status = 'running' AND finished_at IS NULL AND error_code IS NULL AND retry_at IS NULL)
                OR (status = 'succeeded' AND finished_at IS NOT NULL AND error_code IS NULL AND retry_at IS NULL)
                OR (status = 'failed' AND finished_at IS NOT NULL AND error_code IS NOT NULL
                    AND error_code IN ('synthetic_failure', 'result_limit')
                    AND (retry_at IS NULL OR error_code = 'synthetic_failure'))
                OR (status IN ('worker_lost', 'execution_timeout', 'cancelled') AND finished_at IS NOT NULL
                    AND error_code IS NOT NULL AND error_code = status
                    AND (status <> 'cancelled' OR retry_at IS NULL))
            )
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX distributed_attempts_one_running_idx
        ON distributed_attempts (run_id, position) WHERE status = 'running'
    """)
    op.execute("""
        INSERT INTO distributed_attempts
            (run_id, position, number, worker_id, claim_token, status, started_at,
             lease_expires_at, finished_at, error_code)
        SELECT run_id, position, 1, worker_id, claim_token,
            CASE WHEN error_code = 'worker_lost' THEN 'worker_lost' ELSE status END,
            started_at, claim_deadline, finished_at, error_code
        FROM distributed_tasks WHERE claim_token IS NOT NULL
    """)
    op.execute("""
        UPDATE distributed_runs SET reconcile_at = LEAST(reconcile_at, clock_timestamp())
        WHERE status IN ('queued', 'running')
    """)


def downgrade() -> None:
    raise RuntimeError("M3 downgrade would discard attempt history")
