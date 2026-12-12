"""Persist immutable workflow versions and terminal reference executions."""

from alembic import op

revision = "0002_workflows"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE workflows (
            id uuid PRIMARY KEY,
            name text NOT NULL UNIQUE CHECK (name ~ '^[a-z][a-z0-9_-]{0,63}$'),
            latest_version integer NOT NULL CHECK (latest_version > 0),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE workflow_versions (
            id uuid PRIMARY KEY,
            workflow_id uuid NOT NULL REFERENCES workflows (id),
            version integer NOT NULL CHECK (version > 0),
            definition json NOT NULL CHECK (json_typeof(definition) = 'object'),
            definition_hash text NOT NULL CHECK (definition_hash ~ '^[0-9a-f]{64}$'),
            task_order text[] NOT NULL CHECK (cardinality(task_order) BETWEEN 1 AND 64),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workflow_id, version)
        )
    """)
    op.execute("""
        CREATE FUNCTION reject_workflow_version_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'workflow versions are immutable' USING ERRCODE = '55000';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER workflow_versions_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON workflow_versions
        FOR EACH STATEMENT EXECUTE FUNCTION reject_workflow_version_mutation()
    """)
    op.execute("""
        CREATE TABLE workflow_runs (
            id uuid PRIMARY KEY,
            version_id uuid NOT NULL REFERENCES workflow_versions (id),
            idempotency_key text NOT NULL UNIQUE
                CHECK (idempotency_key ~ '^[A-Za-z0-9_.-]{1,64}$'),
            status text NOT NULL CHECK (status IN ('succeeded', 'failed')),
            started_at timestamptz NOT NULL,
            finished_at timestamptz NOT NULL CHECK (finished_at >= started_at)
        )
    """)
    op.create_index(
        "workflow_runs_version_id_idx", "workflow_runs", ["version_id", "id"]
    )
    op.execute("""
        CREATE TABLE task_results (
            run_id uuid NOT NULL REFERENCES workflow_runs (id),
            task_id text NOT NULL CHECK (task_id ~ '^[a-z][a-z0-9_-]{0,63}$'),
            position smallint NOT NULL CHECK (position BETWEEN 0 AND 63),
            depends_on text[] NOT NULL CHECK (cardinality(depends_on) <= 16),
            status text NOT NULL,
            output json CHECK (octet_length(output::text) <= 8192),
            error_code text,
            PRIMARY KEY (run_id, position),
            UNIQUE (run_id, task_id),
            CHECK (
                (status = 'succeeded' AND output IS NOT NULL AND error_code IS NULL)
                OR (status = 'failed' AND output IS NULL AND error_code IS NOT NULL
                    AND error_code IN ('synthetic_failure', 'result_limit'))
                OR (status = 'skipped' AND output IS NULL AND error_code IS NOT NULL
                    AND error_code = 'dependency_failed')
            )
        )
    """)


def downgrade() -> None:
    raise RuntimeError("M1 downgrade would discard workflow and run data")
