import secrets
from collections.abc import AsyncIterator

import asyncpg
import pytest
import pytest_asyncio
from httpx2 import ASGITransport, AsyncClient
from nexus.config import Settings
from nexus.main import create_app


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NEXUS_POSTGRES_PASSWORD", secrets.token_hex(32))
    monkeypatch.setenv("NEXUS_REDIS_PASSWORD", secrets.token_hex(32))
    monkeypatch.setenv("NEXUS_PROBE_TIMEOUT", "0.1")
    return Settings()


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
    app = create_app(db_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as api,
    ):
        yield api


@pytest_asyncio.fixture
async def isolated_queue(sql: asyncpg.Connection) -> None:
    await sql.execute(
        "TRUNCATE distributed_attempts, distributed_tasks, distributed_runs"
    )
