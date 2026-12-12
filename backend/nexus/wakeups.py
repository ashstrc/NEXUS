"""Bounded Redis Stream hints. PostgreSQL polling is always available."""

import asyncio
from collections.abc import Awaitable
from typing import cast
from uuid import UUID

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from nexus.config import Settings

STREAM = "nexus:m2:wakeups"
STREAM_LENGTH = 256
POLL_MS = 500
READ_COUNT = 32


class Wakeups:
    def __init__(self, settings: Settings) -> None:
        self.redis = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password.get_secret_value(),
            socket_connect_timeout=0.2,
            socket_timeout=0.75,
            retry=Retry(NoBackoff(), 0),
            max_connections=8,
        )
        self.cursor = b"0-0"

    async def publish(self, run_id: UUID) -> None:
        try:
            async with asyncio.timeout(0.25):
                await self.redis.xadd(
                    STREAM,
                    {"run_id": str(run_id)},
                    maxlen=STREAM_LENGTH,
                    approximate=False,
                )
        except (RedisError, TimeoutError, OSError):
            # The transaction is already committed. Every consumer will poll.
            return

    async def wait(self, stopping: asyncio.Event) -> None:
        if stopping.is_set():
            return
        try:
            async with asyncio.timeout(0.75):
                entries = await cast(
                    Awaitable[
                        list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]]
                    ],
                    self.redis.xread(
                        {STREAM: self.cursor}, count=READ_COUNT, block=POLL_MS
                    ),
                )
                if entries and entries[0][1]:
                    self.cursor = entries[0][1][-1][0]
        except (RedisError, TimeoutError, OSError):
            self.cursor = b"0-0"
            await pause(stopping, POLL_MS / 1000)

    async def close(self) -> None:
        await self.redis.aclose()


async def pause(stopping: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stopping.wait(), seconds)
    except TimeoutError:
        pass
