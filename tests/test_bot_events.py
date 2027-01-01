"""Kiểm tra dữ liệu bridge chuyển cho callback cũ và hành động của BotContext."""

from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock, call

import pytest

from _messaging._router import BotContext, parse_bridge_event


def test_legacy_message_keeps_an_immutable_snapshot_of_the_bridge_event() -> None:
    image = {"type": " Image ", "width": 640, "height": -1, "fileSize": True}
    data = {
        "id": "current",
        "text": "  tin nhắn  ",
        "senderId": 7,
        "senderJid": "7:2@msgr",
        "threadId": 42,
        "chatJid": "group@msgr",
        "timestampMs": 123,
        "replyTo": {"messageId": "parent"},
        "attachments": [None, image],
    }
    event = parse_bridge_event("bot", {"type": "e2eeMessage", "data": data})
    assert event is not None
    image.clear()
    data.clear()

    message = event.to_bot_message()
    assert message is not None and message.e2ee
    assert (message.account, message.timestamp_ms) == ("bot", 123)
    assert message.target == "group@msgr"
    assert (message.sender_id, message.sender_jid) == ("7", "7:2@msgr")
    assert (message.message_id, message.reply_to_id) == ("current", "parent")
    assert message.text == "  tin nhắn  "
    (attachment,) = message.attachments
    assert attachment.type == "image" and attachment.width == 640
    assert attachment.height == attachment.file_size == 0
    with pytest.raises(FrozenInstanceError):
        setattr(attachment, "width", 320)
    with pytest.raises(FrozenInstanceError):
        setattr(event, "target", 8)


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("reaction", {"threadId": 42, "actorId": 7, "messageId": "m"}),
        (
            "e2eeReaction",
            {
                "chatJid": "group@msgr",
                "senderId": 0,
                "senderJid": "7:2@msgr",
                "messageId": "m",
            },
        ),
        ("readReceipt", {"threadId": 42, "readerId": 7}),
        ("typing", {"threadId": 42, "senderId": 7}),
    ],
)
def test_self_filter_uses_the_actor_of_each_event(
    kind: str, data: dict[str, object]
) -> None:
    raw: dict[str, object] = {"type": kind, "data": data}
    assert parse_bridge_event("bot", raw, actor="7") is None
    other = parse_bridge_event("bot", raw, actor="42")
    assert other is not None
    assert parse_bridge_event("bot", raw, actor="7", include_self=True) == other


@pytest.mark.parametrize("target", [None, True, 0, -1, 2**63, "42", "bad jid@msgr"])
def test_unsend_rejects_invalid_thread_or_jid(target: object) -> None:
    data = {"messageId": "m", "threadId": target}
    assert parse_bridge_event("bot", {"type": "messageUnsend", "data": data}) is None


@pytest.mark.asyncio
async def test_group_actions_use_the_thread_and_fall_back_to_event_time() -> None:
    thread = 2**63 - 1
    data = {
        "threadId": thread,
        "threadType": 2,
        "senderId": 7,
        "id": "m",
        "text": "chào",
        "timestampMs": 0,
    }
    event = parse_bridge_event(
        "bot", {"type": "message", "timestamp": 555, "data": data}
    )
    assert event is not None
    bot = AsyncMock()
    ctx = BotContext(bot, event)
    await ctx.typing(False, is_group=True)
    await ctx.mark_read()
    await ctx.mark_read(777)
    bot.send_typing.assert_awaited_once_with(
        thread, is_typing=False, is_group=True, thread_type=2
    )
    assert bot.mark_read.await_args_list == [call(thread, 555), call(thread, 777)]


@pytest.mark.asyncio
async def test_context_does_not_guess_missing_targets_or_message_ids() -> None:
    edit = parse_bridge_event(
        "bot", {"type": "messageEdit", "data": {"messageId": "m"}}
    )
    receipt = parse_bridge_event(
        "bot", {"type": "readReceipt", "data": {"threadId": 42, "readerId": 7}}
    )
    assert edit is not None and receipt is not None
    bot = AsyncMock()
    with pytest.raises(ValueError):
        await BotContext(bot, edit).reply("chào")
    with pytest.raises(ValueError):
        await BotContext(bot, receipt).unsend()
    bot.send_text.assert_not_called()
    bot.unsend_message.assert_not_called()


@pytest.mark.asyncio
async def test_e2ee_context_quotes_files_on_request_and_rejects_mark_read() -> None:
    data = {
        "id": "current",
        "text": "gửi tệp",
        "chatJid": "group@msgr",
        "senderJid": "7:2@msgr",
        "replyTo": {"messageId": "parent"},
    }
    event = parse_bridge_event("bot", {"type": "e2eeMessage", "data": data})
    assert event is not None
    bot = AsyncMock()
    ctx = BotContext(bot, event)
    await ctx.send_file(b"a", "a.txt", reply=True)
    await ctx.send_file(b"b", "b.txt")
    quoted, plain = bot.send_file.await_args_list
    assert quoted.args[0] == plain.args[0] == "group@msgr"
    assert quoted.kwargs["reply_to_id"] == "current"
    assert quoted.kwargs["reply_to_sender_jid"] == "7:2@msgr"
    assert plain.kwargs["reply_to_id"] == plain.kwargs["reply_to_sender_jid"] == ""
    with pytest.raises(ValueError):
        await ctx.mark_read()
    bot.mark_read.assert_not_called()
