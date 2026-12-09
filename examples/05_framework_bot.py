"""Ví dụ bot dùng BotRouter, lệnh, middleware và sự kiện đa dạng (v2.4.0)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable

from fbchat_v2 import BotContext, BotRouter, MessengerBot
from fbchat_v2._core._session_config import open_session_storage


def build_bot() -> MessengerBot:
    """Khởi tạo MessengerBot kèm sub-router lệnh, middleware và handler sự kiện."""
    admin_ids = frozenset(
        item.strip()
        for item in os.environ.get("FB_ADMIN_IDS", "").split(",")
        if item.strip()
    )
    bot = MessengerBot(
        "assistant",
        storage=open_session_storage(),
        proxy=os.environ.get("FB_HTTP_PROXY") or None,
    )

    @bot.use
    async def attach_role(
        ctx: BotContext, call_next: Callable[[], Awaitable[None]]
    ) -> None:
        ctx.state["is_admin"] = bool(admin_ids) and ctx.event.sender_id in admin_ids
        await call_next()

    commands = BotRouter()

    @commands.command("ping", aliases=("p",))
    async def on_ping(ctx: BotContext) -> None:
        await ctx.typing(True)
        await ctx.react("👍")
        await ctx.reply("pong")

    @commands.command("echo")
    async def on_echo(ctx: BotContext) -> None:
        if not ctx.raw_args:
            await ctx.reply("Cú pháp: /echo <nội dung>")
            return
        if len(ctx.raw_args) > 2000:
            await ctx.reply("Nội dung tối đa 2000 ký tự.")
            return
        await ctx.reply(ctx.raw_args)

    @commands.command("status", allowed_senders=admin_ids or None)
    async def on_status(ctx: BotContext) -> None:
        if admin_ids and not ctx.state.get("is_admin"):
            await ctx.reply("Chỉ admin mới dùng được lệnh này.")
            return
        snap = bot.metrics.snapshot()
        await ctx.reply(
            f"Trạng thái: {snap.connection_state} | nhận: {snap.messages_received} | gửi: {snap.messages_sent}"
        )

    bot.include_router(commands)

    @bot.on_attachment(attachment_type="image")
    async def on_image(ctx: BotContext) -> None:
        first = ctx.event.attachments[0]
        await ctx.react("🖼️")
        await ctx.reply(f"Đã nhận ảnh ({first.mime_type or 'image'}).")

    @bot.on_reaction(emoji="❤️")
    async def on_heart(ctx: BotContext) -> None:
        if ctx.event.target is not None:
            await ctx.send_text("Cảm ơn bạn đã thả tim!")

    return bot


async def main() -> None:
    bot = build_bot()
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
