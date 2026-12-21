"""Kiểm thử offline cho BotRouter, BotEvent, BotContext, MessengerBot và BridgeActions."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import logging
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from fbchat_v2 import (
    BotAttachment,
    BotContext,
    BotError,
    BotEvent,
    BotRouter,
    BridgeActions,
    EnvSessionStorage,
    MessengerBot,
)
from fbchat_v2._messaging import _bot
from fbchat_v2._messaging._router import parse_bridge_event, parse_command


def test_parse_bridge_event_covers_all_supported_event_types_and_privacy() -> None:
    regular = parse_bridge_event(
        "support",
        {
            "type": "message",
            "timestamp": 1700000000000,
            "data": {
                "id": "mid.secret-1",
                "threadId": 42,
                "threadName": "Nhóm bí mật",
                "threadType": 2,
                "senderId": 77,
                "text": "Nội dung riêng tư",
                "replyTo": {"messageId": "mid.parent", "text": "Tin gốc"},
                "attachments": [
                    {
                        "type": "image",
                        "url": "https://cdn.fbcdn.net/secret.jpg",
                        "fileName": "secret.jpg",
                        "mimeType": "image/jpeg",
                        "fileSize": 1024,
                        "width": 800,
                        "height": 600,
                    }
                ],
            },
        },
        actor="100",
    )
    assert regular is not None
    assert regular.kind == "message"
    assert regular.e2ee is False
    assert regular.target == 42
    assert regular.sender_id == "77"
    assert regular.reply_to_id == "mid.parent"
    assert len(regular.attachments) == 1
    assert regular.attachments[0].type == "image"
    # Đảm bảo repr không rò rỉ dữ liệu nhạy cảm
    event_repr = repr(regular)
    att_repr = repr(regular.attachments[0])
    assert "Nội dung riêng tư" not in event_repr
    assert "mid.secret-1" not in event_repr
    assert "Nhóm bí mật" not in event_repr
    assert "secret.jpg" not in att_repr
    assert "fbcdn.net" not in att_repr

    # Attachment-only E2EE message vẫn tới router, nhưng không đẩy sang legacy on_message
    e2ee_att = parse_bridge_event(
        "support",
        {
            "type": "e2eeMessage",
            "data": {
                "id": "e2ee-1",
                "chatJid": "peer@msgr",
                "senderJid": "77@msgr",
                "senderId": 77,
                "text": "",
                "attachments": [
                    {
                        "type": "image",
                        "directPath": "/v/t1/secret",
                        "mediaKey": "a2V5",
                        "mediaSha256": "c2hh",
                        "mediaEncSha256": "ZW5j",
                        "mimeType": "image/png",
                        "fileSize": 512,
                    }
                ],
            },
        },
        actor="100",
    )
    assert e2ee_att is not None
    assert e2ee_att.e2ee is True
    assert e2ee_att.has_attachments is True
    assert e2ee_att.has_text is False
    assert e2ee_att.attachments[0].is_e2ee_downloadable is True
    assert e2ee_att.to_bot_message() is None

    # Reaction, E2EE unreaction, edit (không có threadId), unsend, typing, read receipt
    reaction = parse_bridge_event(
        "support",
        {
            "type": "reaction",
            "data": {
                "messageId": "m1",
                "threadId": 42,
                "actorId": 77,
                "reaction": "❤️",
                "timestampMs": 123,
            },
        },
        actor="100",
    )
    assert (
        reaction is not None and reaction.kind == "reaction" and reaction.emoji == "❤️"
    )
    assert reaction.is_unreaction is False

    unreact = parse_bridge_event(
        "support",
        {
            "type": "e2eeReaction",
            "data": {
                "messageId": "m2",
                "chatJid": "peer@msgr",
                "senderJid": "77@msgr",
                "senderId": 77,
                "reaction": "",
            },
        },
        actor="100",
    )
    assert (
        unreact is not None and unreact.is_unreaction is True and unreact.e2ee is True
    )

    edit = parse_bridge_event(
        "support",
        {
            "type": "messageEdit",
            "data": {
                "messageId": "m3",
                "threadId": 0,
                "newText": "Đã sửa",
                "editCount": 2,
            },
        },
        actor="100",
    )
    assert edit is not None and edit.kind == "edit" and edit.target is None
    assert edit.text == "Đã sửa" and edit.edit_count == 2

    unsend = parse_bridge_event(
        "support",
        {
            "type": "messageUnsend",
            "data": {"messageId": "m4", "threadId": "peer@msgr", "isE2EE": True},
        },
        actor="100",
    )
    assert unsend is not None and unsend.kind == "unsend" and unsend.e2ee is True
    assert unsend.target == "peer@msgr"

    typing = parse_bridge_event(
        "support",
        {"type": "typing", "data": {"threadId": 42, "senderId": 77, "isTyping": True}},
        actor="100",
    )
    assert typing is not None and typing.kind == "typing" and typing.is_typing is True

    receipt = parse_bridge_event(
        "support",
        {
            "type": "readReceipt",
            "data": {
                "threadId": 42,
                "readerId": 77,
                "readWatermarkTimestampMs": 9999,
            },
        },
        actor="100",
    )
    assert (
        receipt is not None
        and receipt.kind == "read_receipt"
        and receipt.watermark_ts == 9999
    )

    e2ee_receipt = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "data": {
                "type": "read",
                "chat": "peer@msgr",
                "sender": "77@msgr",
                "messageIds": ["m9"],
            },
        },
        actor="100",
    )
    assert (
        e2ee_receipt is not None
        and e2ee_receipt.kind == "read_receipt"
        and e2ee_receipt.e2ee is True
        and e2ee_receipt.message_id == "m9"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("receipt_type", "message_ids", "expected_kind", "expected_ids"),
    [
        ("", ["m1", "m2"], "delivery_receipt", ("m1", "m2")),
        ("read", ["m1"], "read_receipt", ("m1",)),
        ("read", ["m2", "m1"], "read_receipt", ("m2", "m1")),
        ("played", ["m1", "m2"], "played_receipt", ("m1", "m2")),
        (
            "read",
            ["bad\x7fid", " m1 ", "m1", "m1", " m2", "m1 ", "M1"],
            "read_receipt",
            ("m1", "m2", "M1"),
        ),
        (
            "read",
            [None, "", 17, "m1", "  ", "bad\n", "m2"],
            "read_receipt",
            ("m1", "m2"),
        ),
    ],
)
async def test_e2ee_receipt_dispatches_one_batch_to_the_matching_handler(
    receipt_type, message_ids, expected_kind, expected_ids
) -> None:
    event = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "timestamp": 1234,
            "data": {
                "type": receipt_type,
                "chat": "peer@msgr",
                "sender": "77@msgr",
                "messageIds": message_ids,
            },
        },
        actor="100",
    )
    assert event is not None and event.kind == expected_kind
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    read, delivered, played = AsyncMock(), AsyncMock(), AsyncMock()
    bot.on_read_receipt()(read)
    bot.on_event("delivery_receipt")(delivered)
    bot.on_event("played_receipt")(played)

    assert await bot.router.dispatch(event, bot) == 1
    handler = {"": delivered, "read": read, "played": played}[receipt_type]
    handler.assert_awaited_once()
    received = handler.await_args.args[0].event
    assert received.receipt_type == (
        "delivered" if receipt_type == "" else receipt_type
    )
    assert received.message_ids == expected_ids
    assert received.message_id == expected_ids[0]
    assert received.e2ee and received.target == "peer@msgr"
    assert received.sender_jid == "77@msgr" and received.timestamp_ms == 1234
    assert all(mid not in repr(received) for mid in expected_ids)
    if receipt_type != "read":
        read.assert_not_awaited()


@pytest.mark.parametrize(("count", "kept"), [(63, 63), (64, 64), (65, 64), (10000, 64)])
def test_e2ee_receipt_limit_counts_only_distinct_valid_ids(count, kept) -> None:
    ids = [f"m{i}" for i in range(count)]
    raw = [None, "bad\x7f", " m0 ", *ids]
    event = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "data": {"type": "", "chat": "peer@msgr", "messageIds": raw},
        },
    )
    assert event is not None
    assert event.message_ids == tuple(ids[:kept])
    assert event.message_id == "m0"


@pytest.mark.parametrize("value", ["m1", "", None])
def test_e2ee_receipt_bounds_work_even_without_64_distinct_ids(value) -> None:
    class CountedIds(list[object]):
        visited = 0

        def __iter__(self) -> Iterator[object]:
            for item in super().__iter__():
                self.visited += 1
                yield item

    raw = CountedIds([value] * 100_000)
    event = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "data": {"type": "read", "chat": "peer@msgr", "messageIds": raw},
        },
    )
    assert raw.visited == 256
    if value == "m1":
        assert event is not None and event.message_ids == ("m1",)
    else:
        assert event is None


def test_e2ee_receipt_includes_last_id_in_scan_window_only() -> None:
    raw = [""] * 255 + [" last ", "outside"]
    event = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "data": {"type": "played", "chat": "peer@msgr", "messageIds": raw},
        },
    )
    assert event is not None
    assert event.message_ids == ("last",) and event.message_id == "last"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("receipt_type", "expected_kind"),
    [
        ("read-self", "read_receipt"),
        ("played-self", "played_receipt"),
        ("sender", "delivery_receipt"),
    ],
)
async def test_self_receipt_requires_opt_in_even_when_sender_differs_from_actor(
    receipt_type, expected_kind
) -> None:
    raw = {
        "type": "e2eeReceipt",
        "data": {
            "type": receipt_type,
            "chat": "peer@msgr",
            "sender": "77@msgr",
            "messageIds": ["m1", "m2"],
        },
    }
    assert parse_bridge_event("support", raw, actor="100", include_self=False) is None
    event = parse_bridge_event("support", raw, actor="100", include_self=True)
    assert event is not None
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    handler = AsyncMock()
    bot.on_event(expected_kind)(handler)
    assert await bot.router.dispatch(event, bot) == 1
    handler.assert_awaited_once()
    received = handler.await_args.args[0].event
    assert received.receipt_type == receipt_type
    assert received.message_ids == ("m1", "m2") and received.message_id == "m1"


@pytest.mark.parametrize(
    "fields",
    [
        {"messageIds": ["m1"]},
        {"type": None, "messageIds": ["m1"]},
        {"type": [], "messageIds": ["m1"]},
        {"type": "unknown", "messageIds": ["m1"]},
        {"type": "retry", "messageIds": ["m1"]},
        {"type": "read"},
        {"type": "read", "messageIds": []},
        {"type": "read", "messageIds": "m1"},
        {"type": "", "messageIds": [False, None, " ", "bad\x00"]},
        {"type": "played", "messageIds": ["\x7fm1", "m2\x7f"]},
        {"type": "read", "messageIds": ["m1"], "sender": "100:2@msgr"},
    ],
)
def test_e2ee_receipt_rejects_unsupported_or_unusable_events(fields) -> None:
    data = {"chat": "peer@msgr", "sender": "77@msgr", **fields}
    assert (
        parse_bridge_event(
            "support", {"type": "e2eeReceipt", "data": data}, actor="100"
        )
        is None
    )


@pytest.mark.asyncio
async def test_regular_read_receipt_dispatches_thread_watermark_without_ids() -> None:
    event = parse_bridge_event(
        "support",
        {
            "type": "readReceipt",
            "data": {"threadId": 42, "readerId": 77, "readWatermarkTimestampMs": 9999},
        },
    )
    assert event is not None
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    read = AsyncMock()
    bot.on_read_receipt()(read)
    assert await bot.router.dispatch(event, bot) == 1
    read.assert_awaited_once()
    received = read.await_args.args[0].event
    assert not received.e2ee and received.target == 42
    assert received.receipt_type == "read"
    assert received.sender_id == "77" and received.watermark_ts == 9999
    assert received.message_id == "" and received.message_ids == ()


@pytest.mark.asyncio
async def test_e2ee_edit_reply_keeps_chat_and_quoted_sender(monkeypatch) -> None:
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    send = AsyncMock(return_value={"messageId": "reply"})
    monkeypatch.setattr(bot, "send_text", send)
    data = {
        "messageId": "mid.original",
        "threadId": "123@msgr",
        "senderId": 456,
        "senderJid": "456@msgr",
        "newText": "Nội dung đã sửa",
        "isE2EE": True,
        "timestampMs": 1700000000123,
        "editCount": 1,
    }
    raw = {"type": "messageEdit", "data": data}
    event = parse_bridge_event("support", raw, actor="100")
    assert event is not None and event.kind == "edit" and event.e2ee
    assert event.target == data["threadId"] and event.sender_id == "456"
    assert event.timestamp_ms == data["timestampMs"] and event.edit_count == 1
    assert event.text == data["newText"] and "456@msgr" not in repr(event)

    @bot.on_edit(when=lambda event: event.e2ee)
    async def reply(ctx: BotContext) -> None:
        await ctx.reply("Đã nhận")

    assert await bot.router.dispatch(event, bot) == 1
    send.assert_awaited_once_with(
        "123@msgr",
        "Đã nhận",
        reply_to_id="mid.original",
        reply_to_sender_jid="456@msgr",
    )
    assert parse_bridge_event("support", raw, actor="456") is None
    assert parse_bridge_event("support", raw, actor="456", include_self=True) == event
    # Dữ liệu E2EE lỗi không được biến thành lệnh trả lời qua kênh thường.
    for target in (0, 123, "123@msgr\n"):
        malformed = {**raw, "data": {**data, "threadId": target}}
        assert parse_bridge_event("support", malformed) is None


def test_parse_bridge_event_rejects_self_and_malformed_payloads() -> None:
    # Self filtering bằng cả senderId và senderJid
    assert (
        parse_bridge_event(
            "bot",
            {
                "type": "e2eeMessage",
                "data": {
                    "id": "m1",
                    "chatJid": "peer@msgr",
                    "senderJid": "100:2@msgr",
                    "text": "self",
                },
            },
            actor="100",
        )
        is None
    )
    assert (
        parse_bridge_event(
            "bot",
            {
                "type": "e2eeMessage",
                "data": {
                    "id": "m1",
                    "chatJid": "peer@msgr",
                    "senderJid": "100:2@msgr",
                    "text": "self",
                },
            },
            actor="100",
            include_self=True,
        )
        is not None
    )
    # Reject bool masquerading as int, empty payload, invalid JID
    assert (
        parse_bridge_event(
            "bot",
            {
                "type": "message",
                "data": {"id": "m1", "threadId": True, "senderId": 7, "text": "hi"},
            },
            actor="100",
        )
        is None
    )
    assert (
        parse_bridge_event(
            "bot",
            {
                "type": "message",
                "data": {"id": "m1", "threadId": 42, "senderId": 7, "text": "   "},
            },
            actor="100",
        )
        is None
    )
    assert (
        parse_bridge_event(
            "bot",
            {
                "type": "e2eeMessage",
                "data": {
                    "id": "m1",
                    "chatJid": "bad jid@msgr",
                    "senderId": 7,
                    "text": "hi",
                },
            },
            actor="100",
        )
        is None
    )
    assert parse_command("/ping   xin   chào") == (
        "ping",
        ("xin", "chào"),
        "xin   chào",
    )
    assert parse_command("/ ping") is None


@pytest.mark.asyncio
async def test_router_commands_middlewares_subrouters_and_error_boundary(
    caplog,
) -> None:
    trace: list[str] = []
    router = BotRouter()
    admin = BotRouter()

    @router.use
    async def outer_mw(ctx: BotContext, call_next) -> None:
        trace.append("outer:before")
        ctx.state["trace"] = True
        await call_next()
        trace.append("outer:after")

    @admin.use
    async def admin_mw(ctx: BotContext, call_next) -> None:
        trace.append("admin:before")
        if ctx.event.sender_id == "blocked":
            trace.append("admin:blocked")
            return
        await call_next()
        trace.append("admin:after")

    @admin.command("ping", aliases=("p",), allowed_senders=("7", "blocked"))
    async def on_ping(ctx: BotContext) -> None:
        trace.append(f"cmd:{ctx.command}:{ctx.raw_args}:{ctx.state['trace']}")

    @router.on_text(pattern=r"chào")
    async def fallback_text(ctx: BotContext) -> None:
        trace.append("fallback")

    router.include_router(admin)

    # Ngăn vòng lặp router
    with pytest.raises(ValueError, match="vòng lặp"):
        router.include_router(router)
    with pytest.raises(ValueError, match="vòng lặp"):
        admin.include_router(router)

    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    cmd_event = BotEvent(
        account="support",
        kind="message",
        target=10,
        message_id="m1",
        sender_id="7",
        text="/P xin   chào",
    )
    matched = await router.dispatch(cmd_event, bot)
    assert matched == 2
    assert trace == [
        "outer:before",
        "fallback",
        "outer:after",
        "outer:before",
        "admin:before",
        "cmd:p:xin   chào:True",
        "admin:after",
        "outer:after",
    ]
    # Kiểm tra stop_on_match=True chặn handler đăng ký sau trên cùng router
    trace.clear()
    ordered = BotRouter()

    @ordered.command("ping", aliases=("p",))
    async def cmd_first(ctx: BotContext) -> None:
        trace.append(f"cmd:{ctx.command}:{ctx.raw_args}")

    @ordered.on_text()
    async def catch_all(ctx: BotContext) -> None:
        trace.append("catch_all")

    assert await ordered.dispatch(cmd_event, bot) == 1
    assert trace == ["cmd:p:xin   chào"]

    # Test short-circuit middleware ở sub-router
    trace.clear()
    blocked_event = BotEvent(
        account="support",
        kind="message",
        target=10,
        message_id="m2",
        sender_id="blocked",
        text="/ping test",
    )
    await admin.dispatch(blocked_event, bot)
    assert trace == ["admin:before", "admin:blocked"]

    # Test double call_next() bị chặn bởi error handler và không rò nội dung chat
    captured: list[str] = []
    buggy = BotRouter()

    @buggy.use
    async def double_next(ctx: BotContext, call_next) -> None:
        await call_next()
        await call_next()

    @buggy.on_error
    async def handle_err(ctx: BotContext, exc: BaseException) -> None:
        captured.append(f"{type(exc).__name__}:{ctx.event.kind}")

    @buggy.on_text()
    async def noop(ctx: BotContext) -> None:
        pass

    with caplog.at_level(logging.WARNING):
        await buggy.dispatch(cmd_event, bot)
    assert captured == ["RuntimeError:message"]
    assert "xin   chào" not in caplog.text


@pytest.mark.asyncio
async def test_failing_when_does_not_stop_listener_or_skip_next_command() -> None:
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    child = bot.include_router(BotRouter())
    seen = []
    completed = asyncio.Event()

    @bot.on_error
    async def capture(ctx: BotContext, exc: BaseException) -> None:
        seen.append((ctx.event.message_id, type(exc)))

    @child.command("go", when=lambda event: event.text.split()[1] == "ok")
    async def run(ctx: BotContext) -> None:
        seen.append((ctx.event.message_id, ctx.raw_args))
        completed.set()

    class Listener:
        def on_message(self, handler):
            self.forward = handler

        async def connect_mqtt(self):
            for mid, text in (("bad", "/go"), ("good", "/go ok")):
                await asyncio.to_thread(
                    self.forward,
                    {
                        "type": "message",
                        "data": {
                            "threadId": 10,
                            "senderId": 123,
                            "id": mid,
                            "text": text,
                        },
                    },
                )
            await asyncio.Event().wait()

    task = asyncio.create_task(bot._run_listener(Listener(), "100"))
    ready = asyncio.create_task(completed.wait())
    try:
        done, _ = await asyncio.wait(
            {task, ready}, timeout=2, return_when=asyncio.FIRST_COMPLETED
        )
        if task in done:
            await task
        assert done == {ready}
        assert seen == [("bad", IndexError), ("good", "ok")]
    finally:
        task.cancel()
        ready.cancel()
        await asyncio.gather(task, ready, return_exceptions=True)


@pytest.mark.asyncio
async def test_when_error_is_local_and_respects_cancellation(caplog) -> None:
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED"))
    child = bot.include_router(BotRouter())
    event = BotEvent("support", "message", text="private-text")
    parent_error = AsyncMock()
    bot.on_error(parent_error)
    local_error = AsyncMock(side_effect=ValueError("private-error"))
    child.on_error(local_error)
    blocked, fallback = AsyncMock(), AsyncMock()

    def fail(_):
        raise RuntimeError("private-predicate")

    child.on("message", when=fail, stop_on_match=True)(blocked)
    child.on("message")(fallback)
    with caplog.at_level(logging.WARNING):
        assert await bot.router.dispatch(event, bot) == 1
    parent_error.assert_not_awaited()
    local_error.assert_awaited_once()
    assert local_error.await_args.args[0].event is event
    assert isinstance(local_error.await_args.args[1], RuntimeError)
    blocked.assert_not_awaited()
    fallback.assert_awaited_once()
    assert caplog.records and "private-" not in caplog.text

    def cancel(_):
        raise asyncio.CancelledError

    bot.on_event("message", when=cancel)(blocked)
    with pytest.raises(asyncio.CancelledError):
        await bot.router.dispatch(event, bot)
    parent_error.assert_not_awaited()


def test_router_rejects_invalid_configurations() -> None:
    router = BotRouter()
    with pytest.raises(ValueError, match="đồng thời"):
        router.command("ping", e2ee_only=True, regular_only=True)
    with pytest.raises(ValueError, match="Tên lệnh"):
        router.command("two words")
    with pytest.raises(ValueError, match="Tiền tố"):
        router.command("ping", prefix="")
    with pytest.raises(ValueError, match="regex"):
        router.on_text(pattern="a" * 300)
    with pytest.raises(ValueError, match="Loại sự kiện"):
        router.on("invalid")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_messenger_bot_multi_handler_and_rich_context_actions(
    monkeypatch,
) -> None:
    done = asyncio.Event()
    calls: list[tuple[str, tuple[object, ...]]] = []

    class FakeActions:
        async def send_reaction(self, thread_id, message_id, emoji):
            calls.append(("react_reg", (thread_id, message_id, emoji)))
            return {}

        async def send_e2ee_reaction(self, chat_jid, message_id, sender_jid, emoji):
            calls.append(("react_e2ee", (chat_jid, message_id, sender_jid, emoji)))
            return {}

        async def edit_message(self, message_id, new_text):
            calls.append(("edit_reg", (message_id, new_text)))
            return {}

        async def edit_e2ee_message(self, chat_jid, message_id, new_text):
            calls.append(("edit_e2ee", (chat_jid, message_id, new_text)))
            return {}

        async def unsend_message(self, message_id):
            calls.append(("unsend_reg", (message_id,)))
            return {}

        async def unsend_e2ee_message(self, chat_jid, message_id):
            calls.append(("unsend_e2ee", (chat_jid, message_id)))
            return {}

        async def send_typing_indicator(
            self, thread_id, is_typing, *, is_group=False, thread_type=1
        ):
            calls.append(("typing_reg", (thread_id, is_typing, is_group, thread_type)))
            return {}

        async def send_e2ee_typing(self, chat_jid, is_typing):
            calls.append(("typing_e2ee", (chat_jid, is_typing)))
            return {}

        async def mark_read(self, thread_id, watermark_ts):
            calls.append(("mark_read", (thread_id, watermark_ts)))
            return {}

        async def send_image(
            self, thread_id, data, *, filename="image.jpg", caption="", reply_to_id=""
        ):
            calls.append(("img_reg", (thread_id, len(data), filename, caption)))
            return {"messageId": "img-1"}

        async def send_e2ee_image(
            self,
            chat_jid,
            data,
            *,
            mime_type="image/jpeg",
            caption="",
            width=0,
            height=0,
            reply_to_id="",
            reply_to_sender_jid="",
        ):
            calls.append(("img_e2ee", (chat_jid, len(data), mime_type, reply_to_id)))
            return {"messageId": "eimg-1"}

        async def send_file(
            self,
            thread_id,
            data,
            filename,
            *,
            mime_type="application/octet-stream",
            caption="",
            reply_to_id="",
        ):
            calls.append(("file_reg", (thread_id, filename, mime_type)))
            return {"messageId": "f-1"}

        async def send_e2ee_document(
            self,
            chat_jid,
            data,
            filename,
            *,
            mime_type="application/octet-stream",
            reply_to_id="",
            reply_to_sender_jid="",
        ):
            calls.append(("doc_e2ee", (chat_jid, filename, mime_type)))
            return {"messageId": "ed-1"}

        async def send_e2ee_audio(self, chat_jid, data, **kwargs):
            calls.append(("audio_e2ee", (chat_jid, len(data), kwargs["ptt"])))
            return {"messageId": "ea-1"}

        async def send_e2ee_video(self, chat_jid, data, **kwargs):
            calls.append(("video_e2ee", (chat_jid, len(data), kwargs["caption"])))
            return {"messageId": "ev-1"}

        async def send_e2ee_sticker(self, chat_jid, data, **kwargs):
            calls.append(("sticker_e2ee", (chat_jid, len(data))))
            return {"messageId": "es-1"}

        async def download_media(self, url):
            calls.append(("dl_reg", (url,)))
            return b"regular-bytes"

        async def download_e2ee_media(
            self,
            direct_path,
            media_key,
            media_sha256,
            media_enc_sha256,
            media_type,
            mime_type,
            file_size,
        ):
            calls.append(("dl_e2ee", (direct_path, media_type)))
            return {"data": b"e2ee-bytes"}

    class FakeListener:
        def __init__(self, session, *, metrics, **kwargs):
            self.metrics = metrics
            self.actions = FakeActions()

        def on_message(self, cb):
            self.cb = cb

        async def connect_mqtt(self):
            self.metrics._connection_changed("connected")
            # Gửi 1 regular command, 1 E2EE image attachment-only, 1 reaction
            self.cb(
                {
                    "type": "message",
                    "data": {
                        "id": "m1",
                        "threadId": 42,
                        "senderId": 7,
                        "text": "/ping hello",
                        "timestampMs": 5555,
                    },
                }
            )
            self.cb(
                {
                    "type": "e2eeMessage",
                    "data": {
                        "id": "m2",
                        "chatJid": "peer@msgr",
                        "senderJid": "7@msgr",
                        "senderId": 7,
                        "text": "",
                        "attachments": [
                            {
                                "type": "file",
                                "directPath": "/v/t1/doc",
                                "mediaKey": "a2V5",
                                "mediaSha256": "c2hh",
                                "mediaEncSha256": "ZW5j",
                                "mimeType": "application/pdf",
                                "fileSize": 10,
                            }
                        ],
                    },
                }
            )
            self.cb(
                {
                    "type": "e2eeReaction",
                    "data": {
                        "messageId": "m2",
                        "chatJid": "peer@msgr",
                        "senderJid": "7@msgr",
                        "senderId": 7,
                        "reaction": "🔥",
                    },
                }
            )
            await asyncio.Event().wait()

        async def send_message(self, thread_id, text, reply_to_id):
            calls.append(("text_reg", (thread_id, text, reply_to_id)))
            return {"messageId": "r1"}

        async def send_e2ee_message(self, chat_jid, text, reply_to_id, sender_jid):
            calls.append(("text_e2ee", (chat_jid, text, reply_to_id, sender_jid)))
            return {"messageId": "r2"}

    monkeypatch.setattr(
        _bot, "dataGetHome", AsyncMock(return_value={"FacebookID": "1"})
    )
    monkeypatch.setattr(_bot, "listeningE2EEEvent", FakeListener)

    bot = MessengerBot("support", storage=EnvSessionStorage("DEMO"))
    legacy_seen: list[str] = []

    @bot.on_message
    async def legacy_one(msg):
        legacy_seen.append(f"1:{msg.text}")

    @bot.on_message
    async def legacy_two(msg):
        legacy_seen.append(f"2:{msg.text}")

    @bot.command("ping")
    async def on_ping(ctx: BotContext) -> None:
        await ctx.typing(True)
        await ctx.mark_read()
        await ctx.react("👍")
        await ctx.edit("edited")
        await ctx.unsend()
        await ctx.send_image(b"img", caption="hi")
        await ctx.send_file(b"doc", "note.txt")
        await ctx.reply(f"pong {ctx.raw_args}")

    @bot.on_attachment(attachment_type="file")
    async def on_doc(ctx: BotContext) -> None:
        raw = await ctx.download_attachment()
        assert raw == b"e2ee-bytes"
        await ctx.typing(True)
        await ctx.react("📄")
        await ctx.send_image(b"eimg", reply=True)
        await ctx.send_file(b"edoc", "reply.pdf")
        await ctx.send_audio(b"ogg")
        await ctx.send_video(b"mp4", caption="vid")
        await ctx.send_sticker(b"webp")
        await ctx.reply("ok")

    @bot.on_reaction(emoji="🔥")
    async def on_fire(ctx: BotContext) -> None:
        await ctx.edit("e2ee-edit")
        await ctx.unsend()
        done.set()

    runner = asyncio.create_task(bot.run())
    try:
        await asyncio.wait_for(done.wait(), 2)
    finally:
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner

    # Cả 2 legacy on_message handler đều chạy (không ghi đè), và chỉ chạy cho text message
    assert legacy_seen == ["1:/ping hello", "2:/ping hello"]
    assert ("typing_reg", (42, True, False, 1)) in calls
    assert ("mark_read", (42, 5555)) in calls
    assert ("react_reg", (42, "m1", "👍")) in calls
    assert ("edit_reg", ("m1", "edited")) in calls
    assert ("unsend_reg", ("m1",)) in calls
    assert ("img_reg", (42, 3, "image.jpg", "hi")) in calls
    assert ("file_reg", (42, "note.txt", "application/octet-stream")) in calls
    assert ("text_reg", (42, "pong hello", "m1")) in calls
    assert ("dl_e2ee", ("/v/t1/doc", "document")) in calls
    assert ("react_e2ee", ("peer@msgr", "m2", "7@msgr", "📄")) in calls
    assert ("img_e2ee", ("peer@msgr", 4, "image/jpeg", "m2")) in calls
    assert ("doc_e2ee", ("peer@msgr", "reply.pdf", "application/octet-stream")) in calls
    assert ("audio_e2ee", ("peer@msgr", 3, True)) in calls
    assert ("video_e2ee", ("peer@msgr", 3, "vid")) in calls
    assert ("sticker_e2ee", ("peer@msgr", 4)) in calls
    assert ("edit_e2ee", ("peer@msgr", "m2", "e2ee-edit")) in calls
    assert ("unsend_e2ee", ("peer@msgr", "m2")) in calls


@pytest.mark.asyncio
async def test_bot_actions_enforce_ready_e2ee_and_https_guards() -> None:
    bot = MessengerBot("support", storage=EnvSessionStorage("DEMO"), enable_e2ee=False)
    with pytest.raises(BotError, match="sẵn sàng"):
        await bot.react(42, "m1", "👍")

    fake_actions = type(
        "Actions",
        (),
        {"download_media": AsyncMock(return_value=b"ok")},
    )()
    bot._listener = type("Listener", (), {"actions": fake_actions})()  # type: ignore[assignment]
    bot.metrics._connection_changed("connected")

    with pytest.raises(ValueError, match="JID"):
        await bot.react("peer@msgr", "m1", "👍")
    with pytest.raises(ValueError, match="HTTPS"):
        await bot.download_attachment(
            BotAttachment(type="image", url="http://insecure.example/a.jpg")
        )
    assert (
        await bot.download_attachment(
            BotAttachment(type="image", url="https://scontent.fbcdn.net/a.jpg")
        )
        == b"ok"
    )


@pytest.mark.asyncio
async def test_bridge_actions_rpc_payloads_and_input_validation() -> None:
    recorded: list[tuple[str, dict[str, object]]] = []

    class StubBridge:
        async def call(self, method: str, params: dict[str, object]):
            recorded.append((method, params))
            return {"ok": True}

        def call_blocking(self, method: str, params: dict[str, object]):
            recorded.append((method, params))
            return {"ok": True}

    actions = BridgeActions(StubBridge())  # type: ignore[arg-type]
    await actions.send_reaction(42, "m1", "👍")
    await actions.send_e2ee_reaction("peer@msgr", "m2", "7@msgr", "❤️")
    await actions.send_image(42, b"\x89PNG", filename="pic.png", caption="ảnh")
    await actions.send_file(
        42, b"abc", filename="report.pdf", mime_type="application/pdf"
    )
    await actions.send_e2ee_document("peer@msgr", b"abc", filename="doc.txt")
    await actions.send_e2ee_video("peer@msgr", b"vid", duration=5)
    await actions.send_e2ee_sticker("peer@msgr", b"webp", width=512, height=512)

    assert [method for method, _ in recorded] == [
        "sendReaction",
        "sendE2EEReaction",
        "sendImage",
        "sendFile",
        "sendE2EEDocument",
        "sendE2EEVideo",
        "sendE2EESticker",
    ]
    assert recorded[2][1]["data"] == base64.b64encode(b"\x89PNG").decode("ascii")
    assert recorded[2][1]["filename"] == "pic.png"
    assert recorded[4][1]["chatJid"] == "peer@msgr"

    with pytest.raises(ValueError, match="thread_id"):
        await actions.send_reaction(True, "m1", "👍")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="filename"):
        await actions.send_file(42, b"abc", filename="../escape.txt")
    with pytest.raises(ValueError, match="rỗng"):
        await actions.send_image(42, b"")
    with pytest.raises(ValueError, match="message_id"):
        await actions.send_reaction(42, "bad\nid", "👍")


@pytest.mark.asyncio
async def test_framework_example_dispatches_commands_offline(monkeypatch) -> None:
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "sample_05_framework_bot", root / "examples" / "05_framework_bot.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.setenv("FB_ADMIN_IDS", "7")
    monkeypatch.setattr(
        module, "open_session_storage", lambda: EnvSessionStorage("UNUSED")
    )
    bot = module.build_bot()
    replied: list[str] = []
    reacted: list[str] = []
    typed: list[bool] = []

    monkeypatch.setattr(
        bot,
        "send_text",
        AsyncMock(side_effect=lambda target, text, **kw: replied.append(text) or {}),
    )
    monkeypatch.setattr(
        bot,
        "react",
        AsyncMock(
            side_effect=lambda target, mid, emoji, **kw: reacted.append(emoji) or {}
        ),
    )
    monkeypatch.setattr(
        bot,
        "send_typing",
        AsyncMock(side_effect=lambda target, **kw: typed.append(kw["is_typing"]) or {}),
    )

    ping_event = BotEvent(
        account="assistant",
        kind="message",
        target=42,
        message_id="m1",
        sender_id="7",
        text="/p",
    )
    await bot.router.dispatch(ping_event, bot)
    assert typed == [True]
    assert reacted == ["👍"]
    assert replied == ["pong"]

    echo_event = BotEvent(
        account="assistant",
        kind="message",
        target=42,
        message_id="m2",
        sender_id="7",
        text="/echo Xin chào v2.4.0",
    )
    await bot.router.dispatch(echo_event, bot)
    assert replied[-1] == "Xin chào v2.4.0"
