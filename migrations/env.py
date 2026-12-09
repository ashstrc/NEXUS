"""Run explicit versioned migrations against the authoritative store."""

import asyncio

from alembic import context
from nexus.config import load_settings
from sqlalchemy import URL, Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine


def migrate(connection: Connection) -> None:
    context.configure(connection=connection)
    with context.begin_transaction():
        # Serialize concurrent runs before Alembic reads the current revision.
        connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(640097200)")
        context.run_migrations()


async def run_online(url: URL) -> None:
    engine = create_async_engine(
        url, poolclass=pool.NullPool, connect_args={"timeout": 3}
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


def run_migrations() -> None:
    url = load_settings().database_url()
    if context.is_offline_mode():
        context.configure(
            url=url, literal_binds=True, dialect_opts={"paramstyle": "named"}
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    asyncio.run(run_online(url))


run_migrations()
