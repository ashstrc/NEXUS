"""Distributed state and real scheduler/worker process integration."""

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import asyncpg
import pytest
from httpx2 import AsyncClient, Response
from nexus import distributed_store
from nexus.config import Settings
from nexus.distributed_store import Claim, DistributedStore
from nexus.runtime import execute_claim
from nexus.wakeups import STREAM, STREAM_LENGTH, Wakeups
from nexus.workflow import ContractError
from nexus.workflow_store import WorkflowStore
from redis.exceptions import RedisError

from tests.test_workflow import task
from tests.test_workflow_postgres import create, run, sample

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("isolated_queue"),
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("NEXUS_TEST_POSTGRES") != "1",
        reason="requires disposable datastores; run bash scripts/test_postgres.sh",
    ),
]
PATH = "/v1/distributed-runs"


@pytest.fixture
def store(db_settings: Settings) -> DistributedStore:
    return DistributedStore(WorkflowStore(db_settings))


async def submit(
    client: AsyncClient,
    version: str,
    key: str | None = None,
    *,
    policy: dict[str, Any] | None = None,
) -> Response:
    body: dict[str, Any] = {"version_id": version}
    if policy is not None:
        body["policy"] = policy
    return await client.post(
        PATH,
        json=body,
        headers={"Idempotency-Key": key or uuid4().hex},
    )


async def enqueue(
    client: AsyncClient,
    *tasks: dict[str, Any],
    policy: dict[str, Any] | None = None,
) -> tuple[UUID, str]:
    version = (await create(client, sample(*tasks)))["id"]
    response = await submit(client, version, policy=policy)
    assert response.status_code == 202, response.text
    return UUID(response.json()["id"]), version


async def details(client: AsyncClient, run_id: UUID) -> dict[str, Any]:
    response = await client.get(f"{PATH}/{run_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


async def claim_task(store: DistributedStore, expected: str) -> Claim:
    result = await store.claim(uuid4())
    assert result is not None and result.task_id == expected
    return result


async def finish(store: DistributedStore, claim: Claim) -> bool:
    output, error = await execute_claim(claim)
    return await store.complete(claim, output=output, error=error)


async def test_atomic_claim_fences_owner_token_and_duplicate_result(
    client: AsyncClient,
    store: DistributedStore,
) -> None:
    run_id, _ = await enqueue(client, task("root", type="add", values=[2, 3]))
    assert await store.claim(uuid4()) is None
    assert (await details(client, run_id))["tasks"][0]["status"] == "pending"
    await store.reconcile()
    attempts = await asyncio.gather(*(store.claim(uuid4()) for _ in range(8)))
    claims = [claim for claim in attempts if claim is not None]
    assert len(claims) == 1
    claim = claims[0]
    assert not await finish(store, replace(claim, token=uuid4()))
    assert not await finish(store, replace(claim, worker_id=uuid4()))
    active = await details(client, run_id)
    assert active["status"] == "running"
    owned = active["tasks"][0]
    assert owned["status"] == "running" and owned["worker_id"] == str(claim.worker_id)
    assert owned["claim_deadline"] > owned["started_at"]
    assert str(claim.token) not in json.dumps(active)
    assert await finish(store, claim)
    assert not await finish(store, claim)
    await store.reconcile()
    result = await details(client, run_id)
    assert result["status"] == "succeeded" and result["tasks"][0]["output"] == 5
    await store.reconcile()
    assert await details(client, run_id) == result


@pytest.mark.parametrize("racing", [False, True])
async def test_fork_join_and_sibling_completion_with_multiple_roots(
    client: AsyncClient,
    store: DistributedStore,
    racing: bool,
) -> None:
    run_id, _ = await enqueue(
        client,
        task(
            "join",
            "left",
            "right",
            "unrelated",
            type="collect",
            task_ids=["left", "right"],
        ),
        task("left", "root", type="add", values=[1, 2]),
        task("right", "root", type="add", values=[7]),
        task("root"),
        task("unrelated", type="constant", value="separate"),
        task("z-disconnected"),
    )
    await store.reconcile()
    for root in ("root", "unrelated", "z-disconnected"):
        assert await finish(store, await claim_task(store, root))
    await store.reconcile()
    left = await claim_task(store, "left")
    right = await claim_task(store, "right")
    assert left.worker_id != right.worker_id
    if racing:
        results = await asyncio.gather(
            finish(store, left), store.reconcile(), finish(store, right)
        )
        assert results[0] is True and results[2] is True
    else:
        assert await finish(store, left)
        await store.reconcile()
        assert await store.claim(uuid4()) is None
        assert await finish(store, right)
    await store.reconcile()
    assert await finish(store, await claim_task(store, "join"))
    await store.reconcile()
    run = await details(client, run_id)
    assert run["status"] == "succeeded"
    assert next(t["output"] for t in run["tasks"] if t["task_id"] == "join") == {
        "left": 3,
        "right": 7,
    }


async def test_failure_propagates_skips_and_allows_independent_success(
    client: AsyncClient,
    store: DistributedStore,
) -> None:
    run_id, _ = await enqueue(
        client,
        task("a", type="fail"),
        task("b", "a"),
        task("c", "b"),
        task("z"),
    )
    await store.reconcile()
    assert await finish(store, await claim_task(store, "a"))
    await store.reconcile()
    active = await details(client, run_id)
    assert active["status"] == "running"
    assert [(t["status"], t["error_code"]) for t in active["tasks"]] == [
        ("failed", "synthetic_failure"),
        ("skipped", "dependency_failed"),
        ("skipped", "dependency_failed"),
        ("ready", None),
    ]
    assert await finish(store, await claim_task(store, "z"))
    await store.reconcile()
    assert (await details(client, run_id))["status"] == "failed"


async def expire(sql: asyncpg.Connection, run_id: UUID, task_id: str) -> None:
    # Move the persisted deadline across database time in the disposable fixture.
    await sql.execute(
        """
        UPDATE distributed_attempts a
        SET started_at = statement_timestamp() - interval '2 seconds',
            heartbeat_at = NULL, lease_expires_at = statement_timestamp()
        FROM distributed_tasks t WHERE a.run_id = $1 AND t.run_id = a.run_id
            AND t.position = a.position AND t.task_id = $2 AND a.status = 'running'
        """,
        run_id,
        task_id,
    )
    await sql.execute(
        "UPDATE distributed_runs SET reconcile_at = clock_timestamp() WHERE id = $1",
        run_id,
    )


async def test_expired_completion_rejected_before_and_after_reconciliation(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
) -> None:
    run_id, _ = await enqueue(
        client, task("root"), task("child", "root"), policy={"max_attempts": 1}
    )
    await store.reconcile()
    claim = await claim_task(store, "root")
    await expire(sql, run_id, "root")
    assert not await finish(store, claim)
    await store.reconcile()
    assert not await finish(store, claim)
    assert await store.claim(uuid4()) is None
    run = await details(client, run_id)
    assert run["status"] == "failed"
    assert [t["error_code"] for t in run["tasks"]] == [
        "worker_lost",
        "dependency_failed",
    ]


async def test_concurrent_idempotency_and_independent_reference_namespace(
    client: AsyncClient,
    sql: asyncpg.Connection,
) -> None:
    version = (await create(client, sample()))["id"]
    other = (await create(client, sample()))["id"]
    key = uuid4().hex
    reference = await run(client, version, key)
    assert reference.status_code == 201
    same = await asyncio.gather(*(submit(client, version, key) for _ in range(8)))
    assert sorted(r.status_code for r in same) == [200] * 7 + [202]
    assert len({r.json()["id"] for r in same}) == 1
    assert (await submit(client, version.upper(), key)).status_code == 200
    assert same[0].headers["location"] == f"{PATH}/{same[0].json()['id']}"
    key = uuid4().hex
    results = await asyncio.gather(
        submit(client, version, key), submit(client, other, key)
    )
    assert sorted(r.status_code for r in results) == [202, 409]
    assert next(r.json() for r in results if r.status_code == 409) == {
        "error": "idempotency_conflict"
    }
    assert await sql.fetchval("SELECT count(*) FROM distributed_runs") == 2
    assert await sql.fetchval("SELECT count(*) FROM distributed_tasks") == 2


@pytest.mark.parametrize("at_commit", [False, True])
async def test_atomic_admission_rolls_back_and_key_can_be_reused(
    client: AsyncClient,
    sql: asyncpg.Connection,
    at_commit: bool,
) -> None:
    version = (await create(client, sample(task("a"), task("b", "a"))))["id"]
    await sql.execute("""
        CREATE FUNCTION reject_m2_task() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.position = 1 THEN RAISE EXCEPTION 'private trigger detail'; END IF;
            RETURN NEW;
        END;
        $$
    """)
    trigger = (
        "CREATE CONSTRAINT TRIGGER fail_admission AFTER INSERT ON distributed_tasks DEFERRABLE INITIALLY DEFERRED"
        if at_commit
        else "CREATE TRIGGER fail_admission BEFORE INSERT ON distributed_tasks"
    )
    await sql.execute(f"{trigger} FOR EACH ROW EXECUTE FUNCTION reject_m2_task()")
    key = uuid4().hex
    try:
        response = await submit(client, version, key)
        assert response.status_code == 503 and response.json() == {
            "error": "storage_unavailable"
        }
        assert await sql.fetchval("SELECT count(*) FROM distributed_runs") == 0
        assert await sql.fetchval("SELECT count(*) FROM distributed_tasks") == 0
    finally:
        await sql.execute(
            "DROP TRIGGER fail_admission ON distributed_tasks; DROP FUNCTION reject_m2_task()"
        )
    assert (await submit(client, version, key)).status_code == 202


async def test_completion_commit_failure_preserves_ownership(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
) -> None:
    run_id, _ = await enqueue(
        client, task("root", type="constant", value={"saved": True})
    )
    await store.reconcile()
    claim = await claim_task(store, "root")
    await sql.execute("""
        CREATE FUNCTION reject_m2_completion() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'private completion detail';
        END;
        $$;
        CREATE CONSTRAINT TRIGGER fail_completion AFTER UPDATE ON distributed_tasks
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION reject_m2_completion();
    """)
    try:
        with pytest.raises(ContractError, match="^storage_unavailable$"):
            await finish(store, claim)
        detail = await details(client, run_id)
        assert detail["status"] == "running"
        assert (
            detail["tasks"][0]["status"] == "running"
            and detail["tasks"][0]["output"] is None
        )
        assert detail["tasks"][0]["worker_id"] == str(claim.worker_id)
        assert detail["tasks"][0]["attempts"][0]["status"] == "running"
    finally:
        await sql.execute(
            "DROP TRIGGER fail_completion ON distributed_tasks; DROP FUNCTION reject_m2_completion()"
        )
    assert await finish(store, claim)
    assert not await finish(store, claim)
    await store.reconcile()
    detail = await details(client, run_id)
    assert detail["status"] == "succeeded" and detail["tasks"][0]["output"] == {
        "saved": True
    }


async def test_admission_cap_and_keyset_pagination(
    client: AsyncClient,
    store: DistributedStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(distributed_store, "MAX_ACTIVE_RUNS", 2)
    version = (await create(client, sample()))["id"]
    keys = [uuid4().hex for _ in range(4)]
    responses = await asyncio.gather(*(submit(client, version, key) for key in keys))
    assert sorted(r.status_code for r in responses) == [202, 202, 429, 429]
    index = next(i for i, r in enumerate(responses) if r.status_code == 202)
    assert (await submit(client, version, keys[index])).status_code == 200
    assert next(r.json() for r in responses if r.status_code == 429) == {
        "error": "queue_full"
    }
    first = (await client.get(PATH, params={"limit": 1})).json()
    second = (
        await client.get(PATH, params={"limit": 1, "cursor": first["next_cursor"]})
    ).json()
    assert (
        first["items"][0]["id"] < second["items"][0]["id"]
        and second["next_cursor"] is None
    )
    assert (await client.get(PATH, params={"limit": 51})).status_code == 422
    assert (await client.get(f"{PATH}/{uuid4()}")).status_code == 404
    await store.reconcile()
    assert await finish(store, await claim_task(store, "root"))
    await store.reconcile()
    assert (await submit(client, version)).status_code == 202


async def wait_for(predicate: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(15):
        while not await predicate():  # noqa: ASYNC110 - observe a different process or datastore
            await asyncio.sleep(0.05)


async def stop(child: asyncio.subprocess.Process) -> None:
    if child.returncode is None:
        child.terminate()
    try:
        await asyncio.wait_for(child.wait(), 5)
    except TimeoutError:
        child.kill()
        await child.wait()


@pytest.mark.parametrize("interrupt", ["graceful", "kill"])
async def test_two_worker_processes_overlap_and_scheduler_restarts(
    client: AsyncClient,
    sql: asyncpg.Connection,
    tmp_path: Path,
    interrupt: str,
) -> None:
    run_id, _ = await enqueue(
        client,
        task("left", type="add", values=[3]),
        task("right", type="add", values=[7]),
        task("join", "left", "right", type="collect", task_ids=["left", "right"]),
        policy={"max_attempts": 1},
    )
    env = {**os.environ, "PYTHONPATH": "backend"}
    children: list[asyncio.subprocess.Process] = []

    async def process(module: str, *args: str) -> asyncio.subprocess.Process:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", module, *args, env=env
        )
        children.append(child)
        return child

    try:
        scheduler = await process("nexus.runtime", "scheduler")
        workers = [uuid4(), uuid4()]
        left_process = await process(
            "tests.worker_harness", str(workers[0]), str(tmp_path)
        )
        right_process = await process(
            "tests.worker_harness", str(workers[1]), str(tmp_path)
        )
        processes = [left_process, right_process]

        async def occupied() -> bool:
            return all((tmp_path / f"{worker}.json").is_file() for worker in workers)

        await wait_for(occupied)
        entries = [
            json.loads((tmp_path / f"{worker}.json").read_text()) for worker in workers
        ]
        assert {entry["task"] for entry in entries} == {"left", "right"}
        assert [entry["pid"] for entry in entries] == [child.pid for child in processes]
        assert left_process.pid != right_process.pid
        active = await details(client, run_id)
        by_task = {t["task_id"]: t for t in active["tasks"]}
        for worker, entry in zip(workers, entries, strict=True):
            assert by_task[entry["task"]]["status"] == "running"
            assert by_task[entry["task"]]["worker_id"] == str(worker)
        assert (
            by_task["join"]["status"] == "pending"
            and by_task["join"]["worker_id"] is None
        )
        print(
            f"Barrier confirmed simultaneous ownership by PIDs {left_process.pid} and {right_process.pid}"
        )

        await stop(scheduler)
        assert scheduler.returncode == 0
        if interrupt == "kill":
            left_process.kill()
            await asyncio.wait_for(left_process.wait(), 5)
            await expire(sql, run_id, entries[0]["task"])
        else:
            left_process.terminate()
        (tmp_path / "release").touch()
        await asyncio.wait_for(left_process.wait(), 5)
        assert left_process.returncode == (0 if interrupt == "graceful" else -9)
        assert (await details(client, run_id))["tasks"][2]["status"] == "pending"
        await process("nexus.runtime", "scheduler")

        async def terminal() -> bool:
            return (await details(client, run_id))["status"] in {"succeeded", "failed"}

        await wait_for(terminal)
        result = await details(client, run_id)
        assert [(t["task_id"], t["position"]) for t in result["tasks"]] == [
            ("left", 0),
            ("right", 1),
            ("join", 2),
        ]
        assert result["status"] == ("failed" if interrupt == "kill" else "succeeded")
        if interrupt == "kill":
            assert result["tasks"][2]["error_code"] == "dependency_failed"
            assert sum(t["error_code"] == "worker_lost" for t in result["tasks"]) == 1
            assert sum(t["status"] == "succeeded" for t in result["tasks"]) == 1
        else:
            assert result["tasks"][2]["output"] == {"left": 3, "right": 7}
            assert result["tasks"][2]["worker_id"] == str(workers[1])
        assert all(t["finished_at"] is not None for t in result["tasks"])
    finally:
        await asyncio.gather(*(stop(child) for child in children))


async def test_redis_duplicate_trim_loss_and_same_client_reconnection(
    db_settings: Settings,
) -> None:
    redis_settings = db_settings.model_copy(
        update={"redis_port": int(os.environ["NEXUS_TEST_REDIS_PORT"])}
    )
    wakeups = Wakeups(redis_settings)
    run_id = uuid4()
    container = os.environ["NEXUS_TEST_REDIS_CONTAINER"]

    async def docker(action: str) -> None:
        child = await asyncio.create_subprocess_exec(
            "docker",
            action,
            container,
            stdout=asyncio.subprocess.DEVNULL,
        )
        assert await asyncio.wait_for(child.wait(), 12) == 0

    async def reconnected() -> bool:
        try:
            await cast(Awaitable[bool], wakeups.redis.ping())
        except (OSError, RedisError):
            return False
        return True

    try:
        for _ in range(STREAM_LENGTH + 4):
            await wakeups.publish(run_id)
        entries = await wakeups.redis.xrange(STREAM)
        assert len(entries) == STREAM_LENGTH
        assert all(fields == {b"run_id": str(run_id).encode()} for _, fields in entries)
        stopping = asyncio.Event()
        await wakeups.wait(stopping)
        first_cursor = wakeups.cursor
        assert first_cursor != b"0-0"
        await docker("stop")
        await wakeups.publish(run_id)
        await wakeups.wait(stopping)
        assert wakeups.cursor == b"0-0"
        await docker("start")
        await wait_for(reconnected)
        await wakeups.publish(run_id)
        await wakeups.wait(stopping)
        assert wakeups.cursor != b"0-0"
    finally:
        await wakeups.close()
