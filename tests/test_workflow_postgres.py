"""Integration contract tests on PostgreSQL with a freshly migrated schema."""

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import pytest_asyncio
from httpx2 import ASGITransport, AsyncClient, Response
from nexus.config import Settings
from nexus.main import create_app

from tests.test_workflow import task, workflow

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("NEXUS_TEST_POSTGRES") != "1",
        reason="requires disposable PostgreSQL; run bash scripts/test_postgres.sh",
    ),
]


@pytest.fixture
def db_settings() -> Settings:
    return Settings()


@pytest_asyncio.fixture
async def sql(db_settings: Settings) -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(
        host=db_settings.postgres_host,
        port=db_settings.postgres_port,
        user="nexus",
        database="nexus",
        password=db_settings.postgres_password.get_secret_value(),
    )
    try:
        yield connection
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def client(db_settings: Settings) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=create_app(db_settings)),
        base_url="http://127.0.0.1",
    ) as api:
        yield api


def sample(*tasks: dict[str, Any]) -> dict[str, Any]:
    return workflow(*(tasks or (task("root"),)), name=f"test-{uuid4().hex}")


async def create(client: AsyncClient, definition: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/v1/workflows", json=definition)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


async def run(client: AsyncClient, version_id: str, key: str) -> Response:
    return await client.post(
        "/v1/runs",
        json={"version_id": version_id},
        headers={"Idempotency-Key": key},
    )


async def test_fresh_database_and_end_to_end_run_after_api_restart(
    client: AsyncClient,
    sql: asyncpg.Connection,
    db_settings: Settings,
) -> None:
    assert (
        await sql.fetchval("SELECT version_num FROM alembic_version")
        == "0002_workflows"
    )
    definition = sample(
        task("join", "right", "left", type="collect", task_ids=["left", "right"]),
        task("left", "source", type="fail"),
        task("right", "source", type="add", values=[1, 2]),
        task("source", type="constant", value={"z": "é", "a": [1.0, -0.0, None]}),
    )
    version = await create(client, definition)
    path = f"/v1/workflows/{version['workflow_id']}"
    assert version["task_order"] == ["source", "left", "right", "join"]
    assert (await client.get(path)).json()["latest_version"] == 1
    assert (await client.get(f"{path}/versions/1")).json() == version
    response = await run(client, version["id"], uuid4().hex)
    assert response.status_code == 201
    stored = response.json()
    assert response.headers["location"] == f"/v1/runs/{stored['id']}"
    assert stored["version_id"] == version["id"]
    assert (
        stored["started_at"].endswith("+00:00")
        and stored["finished_at"] >= stored["started_at"]
    )
    assert stored["status"] == "failed"
    assert [
        (value["task_id"], value["position"], value["status"], value["error_code"])
        for value in stored["tasks"]
    ] == [
        ("source", 0, "succeeded", None),
        ("left", 1, "failed", "synthetic_failure"),
        ("right", 2, "succeeded", None),
        ("join", 3, "skipped", "dependency_failed"),
    ]
    assert stored["tasks"][2]["output"] == 3
    assert stored["tasks"][3]["depends_on"] == ["left", "right"]
    async with AsyncClient(
        transport=ASGITransport(app=create_app(db_settings)),
        base_url="http://127.0.0.1",
    ) as restarted:
        assert (await restarted.get(response.headers["location"])).json() == stored
        assert (await restarted.get(f"{path}/versions/1")).json() == version


async def test_concurrent_workflow_names_and_version_creation(
    client: AsyncClient,
    sql: asyncpg.Connection,
) -> None:
    definition = sample()
    first, second = await asyncio.gather(
        client.post("/v1/workflows", json=definition),
        client.post("/v1/workflows", json=definition),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    created, conflict = (first, second) if first.status_code == 201 else (second, first)
    assert conflict.json() == {"error": "workflow_exists"}
    initial = created.json()
    path = f"/v1/workflows/{initial['workflow_id']}/versions"
    wrong = await client.post(path, json=sample())
    assert wrong.status_code == 422 and wrong.json() == {
        "error": "workflow_name_mismatch"
    }

    submissions = await asyncio.gather(
        *(client.post(path, json=definition) for _ in range(8))
    )
    assert all(response.status_code == 201 for response in submissions)
    data = [response.json() for response in submissions]
    assert sorted(entry["version"] for entry in data) == list(range(2, 10))
    assert len({entry["id"] for entry in data}) == 8
    assert {entry["definition_hash"] for entry in data} == {initial["definition_hash"]}
    assert (await client.get(f"{path}/1")).json() == initial
    workflow_id = UUID(initial["workflow_id"])
    assert (
        await sql.fetchval(
            "SELECT latest_version FROM workflows WHERE id=$1", workflow_id
        )
        == 9
    )

    with pytest.raises(asyncpg.UniqueViolationError):
        await sql.execute(
            """
            INSERT INTO workflow_versions (id, workflow_id, version, definition, definition_hash, task_order)
            SELECT $1, workflow_id, version, definition, definition_hash, task_order
            FROM workflow_versions WHERE workflow_id = $2 AND version = 1
            """,
            uuid4(),
            workflow_id,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE workflow_versions SET definition_hash = repeat('a', 64)",
        "DELETE FROM workflow_versions",
        "TRUNCATE workflow_versions CASCADE",
    ],
)
async def test_database_rejects_version_mutation(
    sql: asyncpg.Connection, mutation: str
) -> None:
    with pytest.raises(asyncpg.ObjectNotInPrerequisiteStateError, match="immutable"):
        # A failed assertion rolls back even if the immutability trigger is missing.
        async with sql.transaction():
            await sql.execute(mutation)
            pytest.fail("database accepted a workflow version mutation")


async def test_concurrent_same_key_returns_a_single_run(
    client: AsyncClient, sql: asyncpg.Connection
) -> None:
    version = await create(client, sample(task("a"), task("b", "a")))
    key = uuid4().hex
    responses = await asyncio.gather(
        *(run(client, version["id"], key) for _ in range(8))
    )
    assert sorted(response.status_code for response in responses) == [200] * 7 + [201]
    result = responses[0].json()
    assert all(response.json() == result for response in responses)
    assert (
        await sql.fetchval(
            "SELECT count(*) FROM workflow_runs WHERE idempotency_key = $1", key
        )
        == 1
    )
    assert (
        await sql.fetchval(
            "SELECT count(*) FROM task_results WHERE run_id = $1", UUID(result["id"])
        )
        == 2
    )
    normalized = await run(client, version["id"].upper(), key)
    assert normalized.status_code == 200 and normalized.json() == result
    assert "idempotency_key" not in result


async def test_concurrent_conflicting_keys_select_one_request(
    client: AsyncClient, sql: asyncpg.Connection
) -> None:
    a = await create(client, sample())
    b = await create(client, sample())
    key = uuid4().hex
    results = await asyncio.gather(run(client, a["id"], key), run(client, b["id"], key))
    assert sorted(result.status_code for result in results) == [201, 409]
    winner = 0 if results[0].status_code == 201 else 1
    assert results[1 - winner].json() == {"error": "idempotency_conflict"}
    assert (
        await sql.fetchval(
            "SELECT count(*) FROM workflow_runs WHERE idempotency_key = $1", key
        )
        == 1
    )
    existing = await run(client, results[winner].json()["version_id"], key)
    assert existing.status_code == 200 and existing.json() == results[winner].json()


@pytest.mark.parametrize("phase", ["insert", "commit"])
async def test_run_write_failure_rolls_back_and_allows_retry(
    client: AsyncClient,
    sql: asyncpg.Connection,
    phase: str,
) -> None:
    version = await create(client, sample(task("a"), task("b", "a"), task("c", "b")))
    key = uuid4().hex
    await sql.execute("""
        CREATE FUNCTION integration_reject_task() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.position = 1 THEN
                RAISE EXCEPTION 'synthetic-private-storage-detail';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    trigger = (
        "CREATE TRIGGER rollback_fixture BEFORE INSERT ON task_results FOR EACH ROW"
        if phase == "insert"
        else "CREATE CONSTRAINT TRIGGER rollback_fixture AFTER INSERT ON task_results "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW"
    )
    await sql.execute(f"{trigger} EXECUTE FUNCTION integration_reject_task()")
    try:
        response = await run(client, version["id"], key)
        assert response.status_code == 503
        assert response.json() == {"error": "storage_unavailable"}
        assert (
            await sql.fetchval(
                "SELECT count(*) FROM workflow_runs WHERE version_id = $1",
                UUID(version["id"]),
            )
            == 0
        )
        assert (
            await sql.fetchval("""
            SELECT count(*) FROM task_results t LEFT JOIN workflow_runs r ON t.run_id = r.id WHERE r.id IS NULL
        """)
            == 0
        )
    finally:
        await sql.execute(
            "DROP TRIGGER rollback_fixture ON task_results; DROP FUNCTION integration_reject_task()"
        )
    retried = await run(client, version["id"], key)
    assert retried.status_code == 201
    assert len(retried.json()["tasks"]) == 3


async def test_invalid_version_and_failed_insert_leave_no_version_gap(
    client: AsyncClient, sql: asyncpg.Connection
) -> None:
    definition = sample()
    version = await create(client, definition)
    path = f"/v1/workflows/{version['workflow_id']}/versions"
    invalid = {**definition, "tasks": [task("a", "b"), task("b", "a")]}
    assert (await client.post(path, json=invalid)).json() == {"error": "cycle"}
    await sql.execute("""
        CREATE FUNCTION integration_reject_version() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'synthetic-private-version-detail';
        END;
        $$;
        CREATE TRIGGER rollback_fixture BEFORE INSERT ON workflow_versions
            FOR EACH ROW EXECUTE FUNCTION integration_reject_version();
    """)
    try:
        response = await client.post(path, json=definition)
        assert response.status_code == 503 and response.json() == {
            "error": "storage_unavailable"
        }
        response = await client.post("/v1/workflows", json=sample())
        assert response.status_code == 503 and response.json() == {
            "error": "storage_unavailable"
        }
        assert (await client.get(path)).json()["items"][0]["version"] == 1
        assert (
            await sql.fetchval("""
            SELECT count(*) FROM workflows w LEFT JOIN workflow_versions v
            ON v.workflow_id = w.id AND v.version = w.latest_version WHERE v.id IS NULL
        """)
            == 0
        )
    finally:
        await sql.execute(
            "DROP TRIGGER rollback_fixture ON workflow_versions; DROP FUNCTION integration_reject_version()"
        )
    retried = await client.post(path, json=definition)
    assert retried.status_code == 201 and retried.json()["version"] == 2


async def test_paginated_reads_and_not_found(
    client: AsyncClient, sql: asyncpg.Connection
) -> None:
    definition = sample()
    version = await create(client, definition)
    versions = f"/v1/workflows/{version['workflow_id']}/versions"
    for _ in range(4):
        assert (await client.post(versions, json=definition)).status_code == 201
        assert (await create(client, sample()))["version"] == 1
        assert (await run(client, version["id"], uuid4().hex)).status_code == 201
    expected_pages: list[tuple[str, list[str] | list[int]]] = [
        (versions, [5, 4, 3, 2, 1]),
        (
            "/v1/workflows",
            [
                str(row["id"])
                for row in await sql.fetch("SELECT id FROM workflows ORDER BY id")
            ],
        ),
        (
            "/v1/runs",
            [
                str(row["id"])
                for row in await sql.fetch("SELECT id FROM workflow_runs ORDER BY id")
            ],
        ),
    ]
    for path, expected in expected_pages:
        first: dict[str, Any] = {"limit": 2}
        received: list[str | int] = []
        for _ in range(len(expected) // 2 + 1):
            response = await client.get(path, params=first)
            assert response.status_code == 200
            data = response.json()
            assert len(data["items"]) <= 2
            received.extend(
                row["version" if path == versions else "id"] for row in data["items"]
            )
            if data["next_cursor"] is None:
                break
            assert data["next_cursor"] == received[-1]
            first["cursor"] = data["next_cursor"]
        assert received == expected

    for path in ("/v1/runs", "/v1/workflows", versions):
        assert (await client.get(path, params={"limit": 51})).status_code == 422
    missing = uuid4()
    for path in (
        f"/v1/workflows/{missing}",
        f"/v1/workflows/{missing}/versions",
        f"{versions}/6",
        f"/v1/runs/{missing}",
    ):
        response = await client.get(path)
        assert response.status_code == 404 and response.json() == {"error": "not_found"}
    assert (await run(client, str(missing), uuid4().hex)).status_code == 404


async def test_run_and_task_database_constraints(
    client: AsyncClient, sql: asyncpg.Connection
) -> None:
    version = await create(client, sample())
    result = (await run(client, version["id"], uuid4().hex)).json()
    run_id = UUID(result["id"])
    with pytest.raises(asyncpg.CheckViolationError):
        await sql.execute(
            "UPDATE workflow_runs SET status = 'running' WHERE id = $1", run_id
        )
    for clause in (
        "status = 'skipped'",
        "output = NULL",
        "error_code = 'synthetic_failure'",
        "position = 64",
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await sql.execute(
                f"UPDATE task_results SET {clause} WHERE run_id = $1", run_id
            )
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await sql.execute(
            "UPDATE task_results SET run_id = $1 WHERE run_id = $2", uuid4(), run_id
        )


async def test_reference_execution_does_not_depend_on_redis(
    client: AsyncClient,
) -> None:
    ready = await client.get("/readyz")
    assert ready.status_code == 503
    assert ready.json()["dependencies"] == {"postgres": "up", "redis": "down"}
    assert (await client.get("/healthz")).status_code == 200
    version = await create(client, sample())
    result = await run(client, version["id"], uuid4().hex)
    assert result.status_code == 201 and result.json()["status"] == "succeeded"
