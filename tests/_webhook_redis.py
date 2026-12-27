"""Keep the fake Redis server and its blocking reads inside one webhook test."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis


@asynccontextmanager
async def webhook_redis_clients(count: int) -> AsyncIterator[list[FakeRedis]]:
    server = FakeServer()
    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(FakeRedis(server=server))
            for _ in range(count)
        ]
        try:
            yield clients
        finally:
            # Cancelling a BLPOP client leaves a server-side read in fakeredis.
            # Wake only this test's readers before the event loop closes.
            async with FakeRedis(server=server) as admin:
                connections = await admin.client_list()
                await asyncio.gather(
                    *(admin.client_unblock(int(conn["id"])) for conn in connections)
                )
