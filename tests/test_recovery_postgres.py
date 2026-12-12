"""M3 recovery, timing and terminal races on disposable PostgreSQL."""

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from httpx2 import AsyncClient
from nexus.attempts import Claim
from nexus.config import Settings
from nexus.distributed_store import DistributedStore
from nexus.workflow_store import WorkflowStore

from tests.test_distributed_postgres import (
    PATH,
    claim_task,
    details,
    enqueue,
    expire,
    finish,
    stop,
    submit,
    wait_for,
)
from tests.test_workflow import task

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.asyncio,
    pytest.mark.usefixtures("isolated_queue"),
    pytest.mark.skipif(
        os.getenv("NEXUS_TEST_POSTGRES") != "1", reason="requires disposable PostgreSQL"
    ),
]


@pytest.fixture
def store(db_settings: Settings) -> DistributedStore:
    return DistributedStore(WorkflowStore(db_settings))


async def cancel(client: AsyncClient, run_id: UUID) -> int:
    return (await client.post(f"{PATH}/{run_id}/cancel", json={})).status_code


async def test_normalized_policy_is_immutable_for_same_key(client: AsyncClient) -> None:
    _, version = await enqueue(client, task("root"))
    key = uuid4().hex
    first = await submit(client, version, key)
    replay = await submit(client, version.upper(), key, policy={})
    assert first.status_code == 202 and replay.status_code == 200
    assert first.json() == replay.json()
    policy = {
        "max_attempts": 3,
        "attempt_timeout_seconds": 60,
        "retry_synthetic_failure": False,
    }
    assert replay.json()["policy"] == policy
    assert (await submit(client, version, key, policy=policy)).status_code == 200
    conflict = await submit(client, version, key, policy={"max_attempts": 2})
    assert conflict.status_code == 409 and conflict.json() == {
        "error": "idempotency_conflict"
    }


async def test_bounded_backoff_exhaustion_and_dependency_gating(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
) -> None:
    run_id, _ = await enqueue(
        client,
        task("a", type="fail"),
        task("b", "a"),
        task("c", "b"),
        task("z"),
        policy={"max_attempts": 5, "retry_synthetic_failure": True},
    )
    await store.reconcile()
    for number in range(1, 6):
        claim = await claim_task(store, "a")
        assert claim.number == number
        assert await finish(store, claim)
        await store.reconcile()
        observed = await details(client, run_id)
        root, child, descendant, _ = observed["tasks"]
        assert root["attempt_count"] == number
        latest = root["attempts"][-1]
        assert (
            latest["status"] == "failed" and latest["error_code"] == "synthetic_failure"
        )
        if number == 5:
            assert root["status"] == "failed" and root["next_eligible_at"] is None
            assert child["status"] == descendant["status"] == "skipped"
            break
        assert root["status"] == "retry_wait"
        assert child["status"] == descendant["status"] == "pending"
        assert latest["retry_at"] == root["next_eligible_at"]
        due = datetime.fromisoformat(latest["retry_at"])
        finished = datetime.fromisoformat(latest["finished_at"])
        assert (due - finished).total_seconds() == 2 ** (number - 1)
        if number == 1:
            assert await finish(store, await claim_task(store, "z"))
        assert await store.claim(uuid4()) is None
        # Advance only pending eligibility in this fixture, leaving attempt history intact.
        await sql.execute(
            "UPDATE distributed_tasks SET next_eligible_at = clock_timestamp() WHERE run_id = $1 AND status = 'retry_wait'",
            run_id,
        )
        await sql.execute(
            "UPDATE distributed_runs SET reconcile_at = clock_timestamp() WHERE id = $1",
            run_id,
        )
        await store.reconcile()
    final = await details(client, run_id)
    assert final["status"] == "failed" and final["tasks"][3]["status"] == "succeeded"
    assert final["tasks"][0]["attempts"][4]["retry_at"] is None


async def test_heartbeat_and_expiry_share_fencing(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
) -> None:
    run_id, _ = await enqueue(client, task("a"), policy={"max_attempts": 2})
    await store.reconcile()
    claim = await claim_task(store, "a")
    before = (await details(client, run_id))["tasks"][0]["attempts"][0]
    assert await store.heartbeat(claim)
    after = (await details(client, run_id))["tasks"][0]["attempts"][0]
    assert after["lease_expires_at"] > before["lease_expires_at"]
    assert after["heartbeat_at"] is not None
    assert after["execution_deadline"] == before["execution_deadline"]
    await expire(sql, run_id, "a")
    renewed, _, completed = await asyncio.gather(
        store.heartbeat(claim),
        store.reconcile(),
        finish(store, claim),
    )
    assert not renewed and not completed
    await (
        store.reconcile()
    )  # The racing scan can skip the run while either fence owns its lock.
    observed = (await details(client, run_id))["tasks"][0]
    assert observed["status"] == "retry_wait"
    assert observed["attempts"][0]["status"] == "worker_lost"


async def test_restart_resumes_retry_and_live_replacement_rejects_stale_fence(
    client: AsyncClient,
    store: DistributedStore,
    db_settings: Settings,
    sql: asyncpg.Connection,
) -> None:
    run_id, _ = await enqueue(client, task("a", type="constant", value="replacement"))
    await store.reconcile()
    original = await claim_task(store, "a")
    await expire(sql, run_id, "a")
    await store.reconcile()
    before = (await details(client, run_id))["tasks"][0]
    assert before["status"] == "retry_wait"
    assert await store.claim(uuid4()) is None

    restarted = DistributedStore(WorkflowStore(db_settings))
    replacement = None

    async def retry_due() -> bool:
        nonlocal replacement
        await restarted.reconcile()
        replacement = await restarted.claim(uuid4())
        return replacement is not None

    await wait_for(retry_due)
    assert replacement is not None and replacement.number == 2
    assert replacement.token != original.token
    active = (await details(client, run_id))["tasks"][0]
    assert active["status"] == "running"
    assert active["attempts"][1]["started_at"] >= before["next_eligible_at"]
    assert not await restarted.heartbeat(original)
    assert not await restarted.complete(original, output='"old"', error=None)
    assert (await details(client, run_id))["tasks"][0] == active
    assert await finish(restarted, replacement)
    await restarted.reconcile()
    result = await details(client, run_id)
    assert (
        result["status"] == "succeeded"
        and result["tasks"][0]["output"] == "replacement"
    )


@pytest.mark.parametrize("transition", ["claim", "complete", "expiry"])
async def test_cancellation_serializes_with_task_transitions(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
    transition: str,
) -> None:
    run_id, _ = await enqueue(client, task("a", type="constant", value="original"))
    await store.reconcile()
    ownership = None
    if transition == "claim":
        result, ownership = await asyncio.gather(
            cancel(client, run_id), store.claim(uuid4())
        )
        assert result == 200
    else:
        ownership = await claim_task(store, "a")
        if transition == "complete":
            result, committed = await asyncio.gather(
                cancel(client, run_id), finish(store, ownership)
            )
            assert result == (409 if committed else 200)
        else:
            await expire(sql, run_id, "a")
            result, _ = await asyncio.gather(cancel(client, run_id), store.reconcile())
            assert result == 200
    await store.reconcile()
    run = await details(client, run_id)
    assert run["status"] == ("succeeded" if result == 409 else "cancelled")
    assert await cancel(client, run_id) == result
    assert await details(client, run_id) == run
    assert await store.claim(uuid4()) is None
    if ownership is not None:
        assert not await store.heartbeat(ownership)
        assert not await finish(store, ownership)
    if result == 200:
        assert run["cancelled_at"] == run["finished_at"]
        assert run["tasks"][0]["status"] == "cancelled"
        assert run["tasks"][0]["error_code"] == "cancelled"
        assert run["tasks"][0]["next_eligible_at"] is None
        assert all(
            a["status"] in {"cancelled", "worker_lost"}
            for a in run["tasks"][0]["attempts"]
        )


async def test_cancellation_preserves_already_committed_work(
    client: AsyncClient,
    store: DistributedStore,
) -> None:
    run_id, _ = await enqueue(
        client, task("a", type="add", values=[2, 3]), task("b", "a")
    )
    await store.reconcile()
    assert await finish(store, await claim_task(store, "a"))
    assert await cancel(client, run_id) == 200
    run = await details(client, run_id)
    assert [t["status"] for t in run["tasks"]] == ["succeeded", "cancelled"]
    assert run["tasks"][0]["output"] == 5
    assert run["tasks"][0]["attempts"][0]["status"] == "succeeded"
    assert not run["tasks"][1]["attempts"]


@pytest.mark.parametrize("scenario", ["kill", "timeout", "cancel"])
async def test_process_level_recovery_and_cooperative_stop(
    client: AsyncClient,
    store: DistributedStore,
    sql: asyncpg.Connection,
    tmp_path: Path,
    scenario: str,
) -> None:
    run_id, _ = await enqueue(
        client,
        task("left", type="add", values=[3]),
        task("join", "left", type="collect", task_ids=["left"]),
        policy={
            "max_attempts": 2 if scenario == "kill" else 1,
            "attempt_timeout_seconds": 4 if scenario == "timeout" else 60,
        },
    )
    env = {
        k: v
        for k, v in {**os.environ, "PYTHONPATH": "backend"}.items()
        if k not in {"NEXUS_POSTGRES_ADMIN_PASSWORD", "POSTGRES_PASSWORD"}
    }
    children: list[asyncio.subprocess.Process] = []

    async def process(module: str, *args: str) -> asyncio.subprocess.Process:
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", module, *args, env=env
        )
        children.append(child)
        return child

    worker = uuid4()
    try:
        scheduler = await process("nexus.runtime", "scheduler")
        original = await process("tests.worker_harness", str(worker), str(tmp_path))

        async def entered() -> bool:
            return (tmp_path / f"{worker}.json").exists()

        await wait_for(entered)
        captured = await sql.fetchrow(
            """
            SELECT claim_token, lease_expires_at, execution_deadline FROM distributed_attempts
            WHERE run_id = $1 AND position = 0 AND number = 1
            """,
            run_id,
        )
        assert captured is not None
        stale = Claim(run_id, "left", 0, worker, captured["claim_token"], "", {}, 1, 60)

        async def renewed() -> bool:
            return bool(
                await sql.fetchval(
                    "SELECT heartbeat_at IS NOT NULL FROM distributed_attempts WHERE run_id = $1 AND position = 0",
                    run_id,
                )
            )

        await wait_for(renewed)
        current = await details(client, run_id)
        assert current["tasks"][1]["status"] == "pending"
        assert str(stale.token) not in json.dumps(current)
        prior = current["tasks"][0]["attempts"][0]
        if scenario == "kill":
            assert (
                datetime.fromisoformat(prior["lease_expires_at"])
                > captured["lease_expires_at"]
            )
            await stop(scheduler)
            original.kill()
            assert await asyncio.wait_for(original.wait(), 5) == -9
            await process("nexus.runtime", "scheduler")
            replacement = await process("nexus.runtime", "worker")
            assert replacement.pid != original.pid
        elif scenario == "cancel":
            assert await cancel(client, run_id) == 200

        async def terminal() -> bool:
            current = await details(client, run_id)
            return current["status"] in {"succeeded", "failed", "cancelled"}

        # The kill case uses a real 10-second lease plus durable one-second backoff.
        async with asyncio.timeout(22):
            while not await terminal():  # noqa: ASYNC110 - another process owns the transition
                await asyncio.sleep(0.05)
        final = await details(client, run_id)
        left, join = final["tasks"]
        assert not await store.heartbeat(stale)
        assert not await store.complete(stale, output='"stale"', error=None)
        assert await details(client, run_id) == final
        if scenario == "kill":
            first, second = left["attempts"]
            assert first["status"] == "worker_lost" and second["status"] == "succeeded"
            assert first["finished_at"] >= first["lease_expires_at"]
            assert datetime.fromisoformat(
                second["started_at"]
            ) >= datetime.fromisoformat(first["retry_at"])
            assert first["worker_id"] == str(worker) and second["worker_id"] != str(
                worker
            )
            assert join["output"] == {"left": 3}
            assert join["started_at"] >= second["finished_at"]
            print(
                f"Worker PID {original.pid} killed; PID {replacement.pid} committed attempt 2 after expiry and backoff. Stale token rejected."
            )
        else:

            async def stopped_compute() -> bool:
                return (tmp_path / f"{worker}.cancelled").is_file()

            await wait_for(stopped_compute)
            if scenario == "timeout":
                entry = left["attempts"][0]
                assert (
                    entry["status"] == "execution_timeout"
                    and join["status"] == "skipped"
                )
                assert entry["finished_at"] >= entry["execution_deadline"]
                assert entry["lease_expires_at"] == entry["execution_deadline"]
            else:
                assert left["attempts"][0]["status"] == join["status"] == "cancelled"
    finally:
        await asyncio.gather(*(stop(child) for child in children))
