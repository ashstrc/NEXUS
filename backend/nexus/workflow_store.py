"""PostgreSQL is the authority for workflow versions and committed run history."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
from pydantic import JsonValue

from nexus.config import Settings
from nexus.workflow import (
    ContractError,
    Definition,
    Graph,
    build_graph,
    definition_hash,
    execute,
)

type Item = dict[str, JsonValue]

WORKFLOW_FIELDS = "id, name, latest_version, created_at"
VERSION_FIELDS = "id, workflow_id, version, definition_hash, created_at"
RUN_FIELDS = "id, version_id, status, started_at, finished_at"


def item(row: asyncpg.Record) -> Item:
    return {
        key: str(value)
        if isinstance(value, UUID)
        else value.astimezone(UTC).isoformat()
        if isinstance(value, datetime)
        else value
        for key, value in row.items()
    }


def required(row: asyncpg.Record | None) -> asyncpg.Record:
    if row is None:
        raise ContractError("not_found", 404)
    return row


def page(rows: list[asyncpg.Record], limit: int, cursor_field: str) -> Item:
    return {
        "items": [item(row) for row in rows[:limit]],
        "next_cursor": item(rows[limit - 1])[cursor_field]
        if len(rows) > limit
        else None,
    }


class WorkflowStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.slots = asyncio.Semaphore(8)

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[asyncpg.Connection]:
        settings = self.settings
        try:
            # Bound queue wait, connection setup, queries and transaction duration.
            async with asyncio.timeout(5), self.slots:
                conn = await asyncpg.connect(
                    host=settings.postgres_host,
                    port=settings.postgres_port,
                    database="nexus",
                    user="nexus",
                    password=settings.postgres_password.get_secret_value(),
                    timeout=3,
                )
                try:
                    yield conn
                finally:
                    conn.terminate()
        except (TimeoutError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            raise ContractError("storage_unavailable", 503) from None

    async def insert_version(
        self, conn: asyncpg.Connection, workflow_id: UUID, version: int, graph: Graph
    ) -> Item:
        serialized = graph.serialized
        row = await conn.fetchrow(
            f"""
            INSERT INTO workflow_versions
                (id, workflow_id, version, definition, definition_hash, task_order)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING {VERSION_FIELDS}
            """,
            uuid4(),
            workflow_id,
            version,
            serialized,
            definition_hash(serialized),
            graph.order,
        )
        return {
            **item(required(row)),
            "definition": json.loads(serialized),
            "task_order": graph.order,
        }

    async def create_workflow(self, graph: Graph) -> Item:
        workflow_id = uuid4()
        async with self.connection() as conn, conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO workflows (id, name, latest_version) VALUES ($1, $2, 1)
                ON CONFLICT (name) DO NOTHING RETURNING id
                """,
                workflow_id,
                graph.definition.name,
            )
            if row is None:
                raise ContractError("workflow_exists", 409)
            return await self.insert_version(conn, workflow_id, 1, graph)

    async def create_version(self, workflow_id: UUID, graph: Graph) -> Item:
        async with (
            self.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            workflow = required(
                await conn.fetchrow(
                    "SELECT name, latest_version FROM workflows WHERE id = $1 FOR UPDATE",
                    workflow_id,
                )
            )
            if workflow["name"] != graph.definition.name:
                raise ContractError("workflow_name_mismatch")
            version: int = workflow["latest_version"] + 1
            if version > 2**31 - 1:
                raise ContractError("version_limit", 409)
            await conn.execute(
                "UPDATE workflows SET latest_version = $2 WHERE id = $1",
                workflow_id,
                version,
            )
            return await self.insert_version(conn, workflow_id, version, graph)

    async def list_workflows(self, limit: int, cursor: UUID | None) -> Item:
        async with self.connection() as conn:
            # Separate first-page and continuation queries keep indexed range scans.
            if cursor is None:
                rows = await conn.fetch(
                    f"SELECT {WORKFLOW_FIELDS} FROM workflows ORDER BY id LIMIT $1",
                    limit + 1,
                )
            else:
                rows = await conn.fetch(
                    f"SELECT {WORKFLOW_FIELDS} FROM workflows WHERE id > $1 ORDER BY id LIMIT $2",
                    cursor,
                    limit + 1,
                )
        return page(rows, limit, "id")

    async def lookup_workflow(self, name: str) -> Item:
        async with self.connection() as conn:
            rows = await conn.fetch(
                f"SELECT {WORKFLOW_FIELDS} FROM workflows WHERE name = $1", name
            )
        return page(rows, 1, "id")

    async def get_workflow(self, workflow_id: UUID) -> Item:
        async with self.connection() as conn:
            return item(
                required(
                    await conn.fetchrow(
                        f"SELECT {WORKFLOW_FIELDS} FROM workflows WHERE id = $1",
                        workflow_id,
                    )
                )
            )

    async def list_versions(
        self, workflow_id: UUID, limit: int, cursor: int | None
    ) -> Item:
        async with self.connection() as conn:
            required(
                await conn.fetchrow(
                    "SELECT id FROM workflows WHERE id = $1", workflow_id
                )
            )
            rows = await conn.fetch(
                f"""
                SELECT {VERSION_FIELDS} FROM workflow_versions
                WHERE workflow_id = $1 AND version <= $2 ORDER BY version DESC LIMIT $3
                """,
                workflow_id,
                (cursor - 1) if cursor is not None else 2**31 - 1,
                limit + 1,
            )
        return page(rows, limit, "version")

    async def get_version(self, workflow_id: UUID, number: int) -> Item:
        async with self.connection() as conn:
            row = required(
                await conn.fetchrow(
                    f"""
                SELECT {VERSION_FIELDS}, definition, task_order
                FROM workflow_versions WHERE workflow_id = $1 AND version = $2
                """,
                    workflow_id,
                    number,
                )
            )
        return {**item(row), "definition": json.loads(row["definition"])}

    async def run_details(self, conn: asyncpg.Connection, run: asyncpg.Record) -> Item:
        tasks = await conn.fetch(
            """
            SELECT task_id, position, depends_on, status, output, error_code
            FROM task_results WHERE run_id = $1 ORDER BY position LIMIT 64
            """,
            run["id"],
        )
        return {
            **item(run),
            "tasks": [
                {
                    **item(task),
                    "output": json.loads(task["output"])
                    if task["output"] is not None
                    else None,
                }
                for task in tasks
            ],
        }

    async def existing_run(
        self, conn: asyncpg.Connection, version_id: UUID, key: str
    ) -> asyncpg.Record | None:
        run = await conn.fetchrow(
            f"SELECT {RUN_FIELDS} FROM workflow_runs WHERE idempotency_key = $1", key
        )
        if run is not None and run["version_id"] != version_id:
            raise ContractError("idempotency_conflict", 409)
        return run

    async def submit(self, version_id: UUID, key: str) -> tuple[Item, bool]:
        async with self.connection() as conn:
            existing = await self.existing_run(conn, version_id, key)
            if existing is not None:
                return await self.run_details(conn, existing), False
            row = required(
                await conn.fetchrow(
                    "SELECT definition FROM workflow_versions WHERE id = $1",
                    version_id,
                )
            )
            graph = build_graph(Definition.model_validate_json(row["definition"]))
            started_at = datetime.now(UTC)
            result = execute(graph)
            finished_at = max(started_at, datetime.now(UTC))
            run_id = uuid4()

            async with conn.transaction(isolation="read_committed"):
                inserted = await conn.fetchrow(
                    f"""
                    INSERT INTO workflow_runs
                        (id, version_id, idempotency_key, status, started_at, finished_at)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    ON CONFLICT (idempotency_key) DO NOTHING RETURNING {RUN_FIELDS}
                    """,
                    run_id,
                    version_id,
                    key,
                    result.status,
                    started_at,
                    finished_at,
                )
                if inserted is None:
                    # At READ COMMITTED a new statement sees the competing commit
                    # that the unique-index insertion just waited for.
                    winner = required(await self.existing_run(conn, version_id, key))
                    return await self.run_details(conn, winner), False
                await conn.executemany(
                    """
                    INSERT INTO task_results
                        (run_id, task_id, position, depends_on, status, output, error_code)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    """,
                    [
                        (
                            run_id,
                            task.task_id,
                            task.position,
                            task.depends_on,
                            task.status,
                            task.output,
                            task.error,
                        )
                        for task in result.tasks
                    ],
                )
                return await self.run_details(conn, inserted), True

    async def get_run(self, run_id: UUID) -> Item:
        async with self.connection() as conn:
            run = required(
                await conn.fetchrow(
                    f"SELECT {RUN_FIELDS} FROM workflow_runs WHERE id = $1", run_id
                )
            )
            return await self.run_details(conn, run)

    async def list_runs(self, limit: int, cursor: UUID | None) -> Item:
        async with self.connection() as conn:
            if cursor is None:
                rows = await conn.fetch(
                    f"SELECT {RUN_FIELDS} FROM workflow_runs ORDER BY id LIMIT $1",
                    limit + 1,
                )
            else:
                rows = await conn.fetch(
                    f"SELECT {RUN_FIELDS} FROM workflow_runs WHERE id > $1 ORDER BY id LIMIT $2",
                    cursor,
                    limit + 1,
                )
        return page(rows, limit, "id")
