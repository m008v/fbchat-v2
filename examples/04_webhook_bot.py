"""Ví dụ nối một tài khoản với webhook đã cấu hình."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

from aiohttp import web

from fbchat_v2 import BotManager, MessengerBot
from fbchat_v2._core._session_config import open_session_storage
from fbchat_v2.webhook import WebhookAdapter, create_health_app


def main() -> None:
    url = os.environ.get("FB_WEBHOOK_URL")
    key = os.environ.get("FB_WEBHOOK_SECRET")
    if not url or not key:
        raise SystemExit("Cần đặt FB_WEBHOOK_URL và FB_WEBHOOK_SECRET.")

    bot = MessengerBot(
        "support",
        storage=open_session_storage(),
        proxy=os.environ.get("FB_HTTP_PROXY") or None,
    )
    manager = BotManager([bot])
    app = create_health_app(manager)
    WebhookAdapter(bot, endpoint=url, secret=key.encode("utf-8")).attach(app)

    async def run_bot(_: web.Application) -> AsyncIterator[None]:
        task = asyncio.create_task(manager.run())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app.cleanup_ctx.append(run_bot)
    web.run_app(app, host="127.0.0.1", port=8765, access_log=None, print=None)


if __name__ == "__main__":
    main()
