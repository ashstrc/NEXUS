"""Bounded, independent dependency probes with a stable public response shape."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal, cast

import asyncpg
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from nexus.config import Settings

CheckStatus = Literal["up", "down"]


class DependencyStatus(BaseModel):
    postgres: CheckStatus
    redis: CheckStatus


class Readiness(BaseModel):
    status: Literal["ready", "unavailable"]
    dependencies: DependencyStatus


async def check_postgres(settings: Settings) -> bool:
    connection = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        database="nexus",
        user="nexus",
        password=settings.postgres_password.get_secret_value(),
        timeout=settings.probe_timeout,
    )
    try:
        result = await connection.fetchval("SELECT 1", timeout=settings.probe_timeout)
        return bool(result == 1)
    finally:
        # Each probe owns its connection. Close the socket without waiting for a
        # server response, including when the query deadline expires.
        connection.terminate()


async def check_redis(settings: Settings) -> bool:
    async with Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value(),
        socket_connect_timeout=settings.probe_timeout,
        socket_timeout=settings.probe_timeout,
        retry=Retry(NoBackoff(), 0),
    ) as client:
        return await cast(Awaitable[bool], client.ping())


async def probe(
    check: Callable[[Settings], Awaitable[bool]], settings: Settings
) -> CheckStatus:
    try:
        async with asyncio.timeout(settings.probe_timeout):
            return "up" if await check(settings) else "down"
    except (TimeoutError, OSError, asyncpg.PostgresError, RedisError):
        # Driver exceptions can contain sensitive connection details.
        return "down"


async def readiness(settings: Settings) -> Readiness:
    postgres, redis = await asyncio.gather(
        probe(check_postgres, settings), probe(check_redis, settings)
    )
    return Readiness(
        status="ready" if postgres == redis == "up" else "unavailable",
        dependencies=DependencyStatus(postgres=postgres, redis=redis),
    )
