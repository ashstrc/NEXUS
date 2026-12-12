-- Seed genuine M2 state after creating the successful diamond through the M1 API.
-- The synthetic outstanding ownership is intentionally still inside its M2 lease.
DO $$
DECLARE
    version uuid;
    terminal uuid := '4d2872fe-ca51-416a-8360-0b66ca18c000';
    active uuid := '4d2872fe-ca51-416a-8360-0b66ca18c001';
    worker uuid := '537f3037-c9fb-4f51-be6b-43f8ed287db1';
BEGIN
    SELECT id INTO STRICT version FROM workflow_versions WHERE workflow_versions.version = 1;
    INSERT INTO distributed_runs
        (id, version_id, idempotency_key, status, created_at, reconcile_at, started_at, finished_at)
    VALUES
        (terminal, version, 'smoke-m2-terminal', 'succeeded',
         now() - interval '30 seconds', NULL, now() - interval '20 seconds', now() - interval '10 seconds'),
        (active, version, 'smoke-m2-active', 'running',
         now() - interval '5 seconds', now(), now() - interval '4 seconds', NULL);
    INSERT INTO distributed_tasks
        (run_id, position, task_id, depends_on, status, worker_id, claim_token,
         ready_at, started_at, claim_deadline, finished_at, output)
    SELECT terminal, fixture.pos, fixture.id, fixture.deps, 'succeeded', worker, gen_random_uuid(),
        now() - interval '20 seconds', now() - interval '19 seconds',
        now() + interval '11 seconds', now() - interval '11 seconds', fixture.output
    FROM (VALUES
        (0, 'source', ARRAY[]::text[], '"synthetic"'::json),
        (1, 'left', ARRAY['source'], '3'::json),
        (2, 'right', ARRAY['source'], '7'::json),
        (3, 'join', ARRAY['left', 'right'], '{"left":3,"right":7}'::json)
    ) AS fixture(pos,id,deps,output);

    INSERT INTO distributed_tasks
        (run_id, position, task_id, depends_on, status, worker_id, claim_token,
         ready_at, started_at, claim_deadline, finished_at, output)
    VALUES
        (active, 0, 'source', ARRAY[]::text[], 'succeeded', worker, gen_random_uuid(),
         now() - interval '4 seconds', now() - interval '3 seconds',
         now() + interval '27 seconds', now() - interval '2 seconds', '"synthetic"'),
        (active, 1, 'left', ARRAY['source'], 'running', worker, gen_random_uuid(),
         now() - interval '2 seconds', now() - interval '1 second',
         now() + interval '29 seconds', NULL, NULL),
        (active, 2, 'right', ARRAY['source'], 'ready', NULL, NULL,
         now() - interval '2 seconds', NULL, NULL, NULL, NULL),
        (active, 3, 'join', ARRAY['left','right'], 'pending', NULL, NULL,
         NULL, NULL, NULL, NULL, NULL);
END;
$$;
