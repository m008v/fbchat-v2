"""Ví dụ nối tài khoản với webhook có ký HMAC và kho Redis đa worker tùy chọn."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os

from aiohttp import web

from fbchat_v2 import BotManager, MessengerBot
from fbchat_v2._core._session_config import open_session_storage
from fbchat_v2.webhook import (
    WebhookAdapter,
    WebhookRetryPolicy,
    create_health_app,
)


def _open_redis_client(url: str | None):
    if not url:
        return None
    from redis.asyncio import Redis

    return Redis.from_url(url)


def main() -> None:
    url = os.environ.get("FB_WEBHOOK_URL")
    key = os.environ.get("FB_WEBHOOK_SECRET")
    if not url or not key:
        raise SystemExit("Cần đặt FB_WEBHOOK_URL và FB_WEBHOOK_SECRET.")

    redis_client = _open_redis_client(os.environ.get("FB_REDIS_URL"))
    bot = MessengerBot(
        "support",
        storage=open_session_storage(),
        proxy=os.environ.get("FB_HTTP_PROXY") or None,
    )
    manager = BotManager([bot], redis=redis_client)
    app = create_health_app(manager)
    WebhookAdapter(
        manager,
        endpoint=url,
        secret=key.encode("utf-8"),
        retry_policy=WebhookRetryPolicy(),
    ).attach(app)

    async def run_bot(_: web.Application) -> AsyncIterator[None]:
        task = asyncio.create_task(manager.run())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if redis_client is not None:
                await redis_client.aclose()

    app.cleanup_ctx.append(run_bot)
    web.run_app(app, host="127.0.0.1", port=8765, access_log=None, print=None)


if __name__ == "__main__":
    main()
