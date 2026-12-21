"""Bộ định tuyến sự kiện, lệnh và middleware cho MessengerBot."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from itertools import islice
from typing import Any, Literal, Protocol, get_args

_LOGGER = logging.getLogger(__name__)

EventKind = Literal[
    "message",
    "reaction",
    "edit",
    "unsend",
    "typing",
    "read_receipt",
    "delivery_receipt",
    "played_receipt",
]
_EVENT_KINDS: frozenset[str] = frozenset(get_args(EventKind))
# whatsmeow dùng chuỗi rỗng cho ReceiptTypeDelivered. Thiếu trường type là lỗi.
_E2EE_RECEIPT_KINDS: dict[str, EventKind] = {
    "": "delivery_receipt",
    "read": "read_receipt",
    "played": "played_receipt",
    "sender": "delivery_receipt",
    "read-self": "read_receipt",
    "played-self": "played_receipt",
}
_SELF_RECEIPT_TYPES = frozenset({"sender", "read-self", "played-self"})
_MAX_RECEIPT_IDS = 64
_MAX_RECEIPT_IDS_SCANNED = 256
_RECEIPT_ID_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MAX_ATTACHMENTS = 64
_MAX_COMMAND_LENGTH = 32
_MAX_PREFIX_LENGTH = 4
_MAX_PATTERN_LENGTH = 256
_MAX_INT64 = 2**63

Predicate = Callable[["BotEvent"], bool]
EventHandler = Callable[["BotContext"], Awaitable[None]]
NextCallable = Callable[[], Awaitable[None]]
Middleware = Callable[["BotContext", NextCallable], Awaitable[None]]
ErrorHandler = Callable[["BotContext", BaseException], Awaitable[None]]


def _positive_int64(value: object) -> int | None:
    if type(value) is int and 0 < value < _MAX_INT64:
        return value
    return None


def _non_negative_int(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    return 0


def _optional_float(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _clean_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _parse_receipt_ids(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    ids: dict[str, None] = {}
    for value in islice(raw, _MAX_RECEIPT_IDS_SCANNED):
        # Kiểm tra trước khi strip() xóa tab hoặc dấu xuống dòng ở hai đầu.
        if not isinstance(value, str) or _RECEIPT_ID_CONTROL.search(value):
            continue
        message_id = value.strip()
        if not message_id:
            continue
        ids[message_id] = None
        if len(ids) == _MAX_RECEIPT_IDS:
            break
    return tuple(ids)


def _sender_str(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if type(value) is int and value > 0:
        return str(value)
    return ""


def _valid_chat_jid(value: object) -> str | None:
    if (
        isinstance(value, str)
        and "@" in value
        and value.strip() == value
        and not any(ch.isspace() or ord(ch) < 32 for ch in value)
    ):
        return value
    return None


@dataclass(frozen=True)
class BotAttachment:
    """Siêu dữ liệu tệp đính kèm chuẩn hóa từ sự kiện Messenger/E2EE."""

    type: str
    url: str = field(default="", repr=False)
    file_name: str = field(default="", repr=False)
    mime_type: str = field(default="", repr=False)
    file_size: int = 0
    width: int = 0
    height: int = 0
    duration: int = 0
    sticker_id: int = 0
    latitude: float | None = field(default=None, repr=False)
    longitude: float | None = field(default=None, repr=False)
    preview_url: str = field(default="", repr=False)
    direct_path: str = field(default="", repr=False)
    media_key: str = field(default="", repr=False)
    media_sha256: str = field(default="", repr=False)
    media_enc_sha256: str = field(default="", repr=False)

    @property
    def is_e2ee_downloadable(self) -> bool:
        return bool(
            self.direct_path
            and self.media_key
            and self.media_sha256
            and self.media_enc_sha256
        )


def _parse_attachments(raw: object) -> tuple[BotAttachment, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    parsed: list[BotAttachment] = []
    for item in raw[:_MAX_ATTACHMENTS]:
        if not isinstance(item, dict):
            continue
        kind = _clean_str(item.get("type")).strip().lower() or "unknown"
        parsed.append(
            BotAttachment(
                type=kind,
                url=_clean_str(item.get("url")),
                file_name=_clean_str(item.get("fileName")),
                mime_type=_clean_str(item.get("mimeType")),
                file_size=_non_negative_int(item.get("fileSize")),
                width=_non_negative_int(item.get("width")),
                height=_non_negative_int(item.get("height")),
                duration=_non_negative_int(item.get("duration")),
                sticker_id=_non_negative_int(item.get("stickerId")),
                latitude=_optional_float(item.get("latitude")),
                longitude=_optional_float(item.get("longitude")),
                preview_url=_clean_str(item.get("previewUrl")),
                direct_path=_clean_str(item.get("directPath")),
                media_key=_clean_str(item.get("mediaKey")),
                media_sha256=_clean_str(item.get("mediaSha256")),
                media_enc_sha256=_clean_str(item.get("mediaEncSha256")),
            )
        )
    return tuple(parsed)


@dataclass(frozen=True)
class BotMessage:
    """Tin nhắn văn bản tối giản dùng cho callback `on_message` và webhook."""

    account: str
    target: int | str = field(repr=False)
    message_id: str = field(repr=False)
    text: str = field(repr=False)
    sender_jid: str = field(default="", repr=False)
    sender_id: str = field(default="", repr=False)
    attachments: tuple[BotAttachment, ...] = field(default=(), repr=False)
    reply_to_id: str = field(default="", repr=False)
    timestamp_ms: int = 0

    @property
    def e2ee(self) -> bool:
        return isinstance(self.target, str)


@dataclass(frozen=True)
class BotEvent:
    """Sự kiện chuẩn hóa cho Messenger thường và E2EE."""

    account: str
    kind: EventKind
    target: int | str | None = field(default=None, repr=False)
    message_id: str = field(default="", repr=False)
    sender_id: str = field(default="", repr=False)
    sender_jid: str = field(default="", repr=False)
    text: str = field(default="", repr=False)
    emoji: str = field(default="", repr=False)
    attachments: tuple[BotAttachment, ...] = field(default=(), repr=False)
    reply_to_id: str = field(default="", repr=False)
    reply_to_text: str = field(default="", repr=False)
    timestamp_ms: int = 0
    is_typing: bool = False
    watermark_ts: int = 0
    edit_count: int = 0
    thread_name: str = field(default="", repr=False)
    thread_type: int = 0
    e2ee: bool = False
    message_ids: tuple[str, ...] = field(default=(), repr=False)
    receipt_type: str | None = None

    @property
    def has_text(self) -> bool:
        return bool(self.text.strip())

    @property
    def has_attachments(self) -> bool:
        return bool(self.attachments)

    @property
    def is_unreaction(self) -> bool:
        return self.kind == "reaction" and not self.emoji

    def to_bot_message(self) -> BotMessage | None:
        """Chuyển event tin nhắn văn bản sang `BotMessage` tương thích ngược."""
        if (
            self.kind != "message"
            or self.target is None
            or not self.message_id
            or not self.has_text
        ):
            return None
        return BotMessage(
            self.account,
            self.target,
            self.message_id,
            self.text,
            self.sender_jid,
            self.sender_id,
            self.attachments,
            self.reply_to_id,
            self.timestamp_ms,
        )


def _is_self_sender(sender_id: str, sender_jid: str, actor: str) -> bool:
    if not actor:
        return False
    if sender_id and sender_id == actor:
        return True
    if sender_jid:
        jid_user = sender_jid.partition("@")[0].partition(":")[0]
        if jid_user == actor:
            return True
    return False


def parse_bridge_event(
    account: str,
    event: dict[str, object],
    *,
    actor: str = "",
    include_self: bool = False,
) -> BotEvent | None:
    """Chuyển raw event từ bridge Go thành `BotEvent` bất biến, an toàn."""
    kind = event.get("type")
    data = event.get("data")
    if not isinstance(kind, str) or not isinstance(data, dict):
        return None
    envelope_ts = _non_negative_int(event.get("timestamp"))

    if kind in ("message", "e2eeMessage"):
        is_e2ee = kind == "e2eeMessage"
        sender_id = _sender_str(data.get("senderId"))
        sender_jid = _clean_str(data.get("senderJid"))
        if not sender_id and not sender_jid:
            return None
        if not include_self and _is_self_sender(sender_id, sender_jid, actor):
            return None
        message_id = _clean_str(data.get("id"))
        if not message_id:
            return None
        text = _clean_str(data.get("text"))
        attachments = _parse_attachments(data.get("attachments"))
        if not text.strip() and not attachments:
            return None

        target: int | str | None
        if is_e2ee:
            target = _valid_chat_jid(data.get("chatJid"))
        else:
            target = _positive_int64(data.get("threadId"))
        if target is None:
            return None

        reply_raw = data.get("replyTo")
        reply_to_id = ""
        reply_to_text = ""
        if isinstance(reply_raw, dict):
            reply_to_id = _clean_str(reply_raw.get("messageId"))
            reply_to_text = _clean_str(reply_raw.get("text"))

        return BotEvent(
            account=account,
            kind="message",
            target=target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            text=text,
            attachments=attachments,
            reply_to_id=reply_to_id,
            reply_to_text=reply_to_text,
            timestamp_ms=_non_negative_int(data.get("timestampMs")) or envelope_ts,
            thread_name=_clean_str(data.get("threadName")),
            thread_type=_non_negative_int(data.get("threadType")),
            e2ee=is_e2ee,
        )

    if kind in ("reaction", "e2eeReaction"):
        is_e2ee = kind == "e2eeReaction"
        sender_id = _sender_str(
            data.get("senderId") if is_e2ee else data.get("actorId")
        )
        sender_jid = _clean_str(data.get("senderJid"))
        if not include_self and _is_self_sender(sender_id, sender_jid, actor):
            return None
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        target = (
            _valid_chat_jid(data.get("chatJid"))
            if is_e2ee
            else _positive_int64(data.get("threadId"))
        )
        if target is None:
            return None
        return BotEvent(
            account=account,
            kind="reaction",
            target=target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            emoji=_clean_str(data.get("reaction")),
            timestamp_ms=_non_negative_int(data.get("timestampMs")) or envelope_ts,
            e2ee=is_e2ee,
        )

    if kind == "messageEdit":
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        raw_thread = data.get("threadId")
        edit_target: int | str | None = (
            _valid_chat_jid(raw_thread)
            if isinstance(raw_thread, str)
            else _positive_int64(raw_thread)
        )
        is_e2ee = bool(data.get("isE2EE")) or isinstance(edit_target, str)
        if is_e2ee and not isinstance(edit_target, str):
            return None
        sender_id = _sender_str(data.get("senderId"))
        sender_jid = _valid_chat_jid(data.get("senderJid")) or ""
        if not include_self and _is_self_sender(sender_id, sender_jid, actor):
            return None
        return BotEvent(
            account=account,
            kind="edit",
            target=edit_target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            text=_clean_str(data.get("newText")),
            edit_count=_non_negative_int(data.get("editCount")),
            timestamp_ms=_non_negative_int(data.get("timestampMs")) or envelope_ts,
            e2ee=is_e2ee,
        )

    if kind == "messageUnsend":
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        raw_thread = data.get("threadId")
        unsend_target: int | str | None = (
            _valid_chat_jid(raw_thread)
            if isinstance(raw_thread, str)
            else _positive_int64(raw_thread)
        )
        if unsend_target is None:
            return None
        is_e2ee = bool(data.get("isE2EE")) or isinstance(unsend_target, str)
        return BotEvent(
            account=account,
            kind="unsend",
            target=unsend_target,
            message_id=message_id,
            timestamp_ms=envelope_ts,
            e2ee=is_e2ee,
        )

    if kind == "typing":
        sender_id = _sender_str(data.get("senderId"))
        if not include_self and _is_self_sender(sender_id, "", actor):
            return None
        typing_target = _positive_int64(data.get("threadId"))
        if typing_target is None:
            return None
        return BotEvent(
            account=account,
            kind="typing",
            target=typing_target,
            sender_id=sender_id,
            is_typing=bool(data.get("isTyping")),
            timestamp_ms=envelope_ts,
            e2ee=False,
        )

    if kind == "readReceipt":
        sender_id = _sender_str(data.get("readerId"))
        if not include_self and _is_self_sender(sender_id, "", actor):
            return None
        receipt_target = _positive_int64(data.get("threadId"))
        if receipt_target is None:
            return None
        return BotEvent(
            account=account,
            kind="read_receipt",
            receipt_type="read",
            target=receipt_target,
            sender_id=sender_id,
            watermark_ts=_non_negative_int(data.get("readWatermarkTimestampMs")),
            timestamp_ms=_non_negative_int(data.get("timestampMs")) or envelope_ts,
            e2ee=False,
        )

    if kind == "e2eeReceipt":
        receipt_type = data.get("type")
        if not isinstance(receipt_type, str):
            return None
        receipt_kind = _E2EE_RECEIPT_KINDS.get(receipt_type)
        if receipt_kind is None:
            return None
        sender_jid = _clean_str(data.get("sender"))
        if not include_self and (
            receipt_type in _SELF_RECEIPT_TYPES
            or _is_self_sender("", sender_jid, actor)
        ):
            return None
        chat_target = _valid_chat_jid(data.get("chat"))
        if chat_target is None:
            return None
        message_ids = _parse_receipt_ids(data.get("messageIds"))
        if not message_ids:
            return None
        return BotEvent(
            account=account,
            kind=receipt_kind,
            receipt_type="delivered" if receipt_type == "" else receipt_type,
            target=chat_target,
            message_id=message_ids[0],
            message_ids=message_ids,
            sender_jid=sender_jid,
            timestamp_ms=envelope_ts,
            e2ee=True,
        )

    return None


def parse_command(
    text: str, *, prefix: str = "/"
) -> tuple[str, tuple[str, ...], str] | None:
    """Tách `(command, args, raw_args)` từ chuỗi tin nhắn theo tiền tố lệnh."""
    if not text or not prefix:
        return None
    stripped = text.strip()
    if not stripped.startswith(prefix):
        return None
    remainder = stripped[len(prefix) :]
    if not remainder or remainder[0].isspace():
        return None
    parts = remainder.split(maxsplit=1)
    command = parts[0].lower()
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    args = tuple(raw_args.split()) if raw_args else ()
    return command, args, raw_args


class BotActionsClient(Protocol):
    """Giao diện hành động tối thiểu mà `BotContext` ủy quyền tới `MessengerBot`."""

    name: str

    async def send_text(
        self,
        target: int | str,
        text: str,
        *,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def react(
        self,
        target: int | str,
        message_id: str,
        emoji: str,
        *,
        sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def edit_message(
        self, target: int | str, message_id: str, new_text: str
    ) -> dict[str, object]: ...

    async def unsend_message(
        self, target: int | str, message_id: str
    ) -> dict[str, object]: ...

    async def send_typing(
        self,
        target: int | str,
        *,
        is_typing: bool = True,
        is_group: bool = False,
        thread_type: int = 1,
    ) -> dict[str, object]: ...

    async def mark_read(
        self, thread_id: int, watermark_ts: int
    ) -> dict[str, object]: ...

    async def send_image(
        self,
        target: int | str,
        data: bytes,
        *,
        filename: str = "image.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def send_file(
        self,
        target: int | str,
        data: bytes,
        filename: str,
        *,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def send_audio(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "audio/ogg; codecs=opus",
        duration: int = 0,
        ptt: bool = True,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def send_video(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "video/mp4",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        duration: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def send_sticker(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "image/webp",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]: ...

    async def download_attachment(self, attachment: BotAttachment) -> bytes: ...


@dataclass(frozen=True)
class BotContext:
    """Ngữ cảnh thao tác trực tiếp trên một sự kiện đang được xử lý."""

    bot: BotActionsClient
    event: BotEvent
    command: str = ""
    args: tuple[str, ...] = ()
    raw_args: str = field(default="", repr=False)
    state: dict[str, Any] = field(default_factory=dict, repr=False)

    def _require_target(self) -> int | str:
        target = self.event.target
        if target is None:
            raise ValueError("Sự kiện không chứa thread ID hoặc JID đích.")
        return target

    def _require_message_id(self) -> str:
        if not self.event.message_id:
            raise ValueError("Sự kiện không chứa message_id để thao tác.")
        return self.event.message_id

    async def reply(self, text: str) -> dict[str, object]:
        return await self.bot.send_text(
            self._require_target(),
            text,
            reply_to_id=self.event.message_id,
            reply_to_sender_jid=self.event.sender_jid,
        )

    async def send_text(
        self,
        text: str,
        *,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:
        return await self.bot.send_text(
            self._require_target(),
            text,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def react(self, emoji: str) -> dict[str, object]:
        return await self.bot.react(
            self._require_target(),
            self._require_message_id(),
            emoji,
            sender_jid=self.event.sender_jid,
        )

    async def unreact(self) -> dict[str, object]:
        return await self.react("")

    async def edit(self, new_text: str) -> dict[str, object]:
        return await self.bot.edit_message(
            self._require_target(),
            self._require_message_id(),
            new_text,
        )

    async def unsend(self) -> dict[str, object]:
        return await self.bot.unsend_message(
            self._require_target(),
            self._require_message_id(),
        )

    async def typing(
        self, is_typing: bool = True, *, is_group: bool = False
    ) -> dict[str, object]:
        return await self.bot.send_typing(
            self._require_target(),
            is_typing=is_typing,
            is_group=is_group,
            thread_type=self.event.thread_type or 1,
        )

    async def mark_read(self, watermark_ts: int | None = None) -> dict[str, object]:
        target = self._require_target()
        if type(target) is not int:
            raise ValueError("mark_read chỉ hỗ trợ hội thoại Messenger thường.")
        ts = self.event.timestamp_ms if watermark_ts is None else watermark_ts
        return await self.bot.mark_read(target, ts)

    async def send_image(
        self,
        data: bytes,
        *,
        filename: str = "image.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        reply: bool = False,
    ) -> dict[str, object]:
        return await self.bot.send_image(
            self._require_target(),
            data,
            filename=filename,
            mime_type=mime_type,
            caption=caption,
            width=width,
            height=height,
            reply_to_id=self.event.message_id if reply else "",
            reply_to_sender_jid=self.event.sender_jid if reply else "",
        )

    async def send_file(
        self,
        data: bytes,
        filename: str,
        *,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply: bool = False,
    ) -> dict[str, object]:
        return await self.bot.send_file(
            self._require_target(),
            data,
            filename,
            mime_type=mime_type,
            caption=caption,
            reply_to_id=self.event.message_id if reply else "",
            reply_to_sender_jid=self.event.sender_jid if reply else "",
        )

    async def send_audio(
        self,
        data: bytes,
        *,
        mime_type: str = "audio/ogg; codecs=opus",
        duration: int = 0,
        ptt: bool = True,
        reply: bool = False,
    ) -> dict[str, object]:
        target = self._require_target()
        if not isinstance(target, str):
            raise ValueError("send_audio chỉ hỗ trợ hội thoại E2EE.")
        return await self.bot.send_audio(
            target,
            data,
            mime_type=mime_type,
            duration=duration,
            ptt=ptt,
            reply_to_id=self.event.message_id if reply else "",
            reply_to_sender_jid=self.event.sender_jid if reply else "",
        )

    async def send_video(
        self,
        data: bytes,
        *,
        mime_type: str = "video/mp4",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        duration: int = 0,
        reply: bool = False,
    ) -> dict[str, object]:
        target = self._require_target()
        if not isinstance(target, str):
            raise ValueError("send_video chỉ hỗ trợ hội thoại E2EE.")
        return await self.bot.send_video(
            target,
            data,
            mime_type=mime_type,
            caption=caption,
            width=width,
            height=height,
            duration=duration,
            reply_to_id=self.event.message_id if reply else "",
            reply_to_sender_jid=self.event.sender_jid if reply else "",
        )

    async def send_sticker(
        self,
        data: bytes,
        *,
        mime_type: str = "image/webp",
        width: int = 0,
        height: int = 0,
        reply: bool = False,
    ) -> dict[str, object]:
        target = self._require_target()
        if not isinstance(target, str):
            raise ValueError("send_sticker chỉ hỗ trợ hội thoại E2EE.")
        return await self.bot.send_sticker(
            target,
            data,
            mime_type=mime_type,
            width=width,
            height=height,
            reply_to_id=self.event.message_id if reply else "",
            reply_to_sender_jid=self.event.sender_jid if reply else "",
        )

    async def download_attachment(
        self, attachment: BotAttachment | None = None
    ) -> bytes:
        chosen = attachment
        if chosen is None:
            if not self.event.attachments:
                raise ValueError("Sự kiện không có tệp đính kèm nào.")
            chosen = self.event.attachments[0]
        return await self.bot.download_attachment(chosen)


@dataclass(frozen=True)
class _Route:
    kind: EventKind
    predicate: Predicate
    handler: EventHandler
    stop_on_match: bool = False
    command_prefix: str | None = None


def _validate_command_name(name: str, prefix: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Tên lệnh phải là chuỗi.")
    clean = name.strip()
    if clean.startswith(prefix):
        clean = clean[len(prefix) :]
    clean = clean.strip().lower()
    if (
        not clean
        or len(clean) > _MAX_COMMAND_LENGTH
        or any(ch.isspace() or ord(ch) < 32 for ch in clean)
    ):
        raise ValueError(
            "Tên lệnh phải là từ đơn ngắn gọn, không chứa khoảng trắng hoặc ký tự điều khiển."
        )
    return clean


def _validate_prefix(prefix: str) -> str:
    if (
        not isinstance(prefix, str)
        or not prefix
        or len(prefix) > _MAX_PREFIX_LENGTH
        or any(ch.isspace() or ord(ch) < 32 for ch in prefix)
    ):
        raise ValueError("Tiền tố lệnh phải dài 1–4 ký tự, không chứa khoảng trắng.")
    return prefix


class BotRouter:
    """Bộ định tuyến nhiều handler, command, middleware và sub-router."""

    def __init__(self) -> None:
        self._routes: list[_Route] = []
        self._middlewares: list[Middleware] = []
        self._children: list[BotRouter] = []
        self._error_handler: ErrorHandler | None = None

    @property
    def has_handlers(self) -> bool:
        return bool(self._routes) or any(child.has_handlers for child in self._children)

    def _contains_router(self, candidate: BotRouter) -> bool:
        if candidate is self:
            return True
        return any(child._contains_router(candidate) for child in self._children)

    def include_router(self, router: BotRouter) -> BotRouter:
        """Gắn một sub-router vào router hiện tại, chống vòng lặp tham chiếu."""
        if not isinstance(router, BotRouter):
            raise TypeError("router phải là thể hiện của BotRouter.")
        if router._contains_router(self):
            raise ValueError("Không thể gắn router tạo thành vòng lặp tham chiếu.")
        if router not in self._children:
            self._children.append(router)
        return router

    def use(self, middleware: Middleware) -> Middleware:
        """Đăng ký middleware chạy quanh mọi handler khớp thuộc router này."""
        self._middlewares.append(middleware)
        return middleware

    def on_error(self, handler: ErrorHandler) -> ErrorHandler:
        """Đăng ký callback xử lý ngoại lệ từ handler hoặc middleware."""
        self._error_handler = handler
        return handler

    def on(
        self,
        kind: EventKind,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        if kind not in _EVENT_KINDS:
            raise ValueError(f"Loại sự kiện không hợp lệ: {kind!r}.")
        predicate = when if when is not None else (lambda _: True)

        def decorator(handler: EventHandler) -> EventHandler:
            self._routes.append(_Route(kind, predicate, handler, stop_on_match))
            return handler

        return decorator

    def command(
        self,
        name: str,
        *,
        aliases: Iterable[str] = (),
        prefix: str = "/",
        e2ee_only: bool = False,
        regular_only: bool = False,
        allowed_senders: Iterable[str | int] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = True,
    ) -> Callable[[EventHandler], EventHandler]:
        if e2ee_only and regular_only:
            raise ValueError("Không thể bật đồng thời e2ee_only và regular_only.")
        clean_prefix = _validate_prefix(prefix)
        accepted = {_validate_command_name(name, clean_prefix)}
        for alias in aliases:
            accepted.add(_validate_command_name(alias, clean_prefix))
        senders = (
            frozenset(str(sender).strip() for sender in allowed_senders)
            if allowed_senders is not None
            else None
        )

        def matches(event: BotEvent) -> bool:
            if e2ee_only and not event.e2ee:
                return False
            if regular_only and event.e2ee:
                return False
            if senders is not None and event.sender_id not in senders:
                return False
            parsed = parse_command(event.text, prefix=clean_prefix)
            if parsed is None or parsed[0] not in accepted:
                return False
            return True if when is None else when(event)

        def decorator(handler: EventHandler) -> EventHandler:
            self._routes.append(
                _Route(
                    "message",
                    matches,
                    handler,
                    stop_on_match=stop_on_match,
                    command_prefix=clean_prefix,
                )
            )
            return handler

        return decorator

    def on_text(
        self,
        *,
        pattern: str | re.Pattern[str] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        compiled: re.Pattern[str] | None = None
        if isinstance(pattern, str):
            if len(pattern) > _MAX_PATTERN_LENGTH:
                raise ValueError("Biểu thức regex vượt quá độ dài tối đa 256 ký tự.")
            compiled = re.compile(pattern)
        elif isinstance(pattern, re.Pattern):
            compiled = pattern
        elif pattern is not None:
            raise TypeError("pattern phải là str, re.Pattern hoặc None.")

        def matches(event: BotEvent) -> bool:
            if not event.has_text:
                return False
            if compiled is not None and compiled.search(event.text) is None:
                return False
            return True if when is None else when(event)

        return self.on("message", when=matches, stop_on_match=stop_on_match)

    def on_attachment(
        self,
        *,
        attachment_type: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        wanted = attachment_type.strip().lower() if attachment_type else None

        def matches(event: BotEvent) -> bool:
            if not event.has_attachments:
                return False
            if wanted is not None and not any(
                att.type == wanted for att in event.attachments
            ):
                return False
            return True if when is None else when(event)

        return self.on("message", when=matches, stop_on_match=stop_on_match)

    def on_reaction(
        self,
        *,
        emoji: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        def matches(event: BotEvent) -> bool:
            if emoji is not None and event.emoji != emoji:
                return False
            return True if when is None else when(event)

        return self.on("reaction", when=matches, stop_on_match=stop_on_match)

    def on_edit(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        return self.on("edit", when=when, stop_on_match=stop_on_match)

    def on_unsend(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        return self.on("unsend", when=when, stop_on_match=stop_on_match)

    def on_typing(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        return self.on("typing", when=when, stop_on_match=stop_on_match)

    def on_read_receipt(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:
        return self.on("read_receipt", when=when, stop_on_match=stop_on_match)

    async def dispatch(
        self,
        event: BotEvent,
        bot: BotActionsClient,
        *,
        _outer_middlewares: tuple[Middleware, ...] = (),
        _outer_error_handler: ErrorHandler | None = None,
        _handled_commands: set[bytes] | None = None,
    ) -> int:
        """Phân phối event qua các route khớp và trả về số route đã chạy."""
        matched, _ = await self._dispatch_internal(
            event,
            bot,
            outer_middlewares=_outer_middlewares,
            outer_error_handler=_outer_error_handler,
            handled_commands=_handled_commands,
        )
        return matched

    async def _dispatch_internal(
        self,
        event: BotEvent,
        bot: BotActionsClient,
        *,
        outer_middlewares: tuple[Middleware, ...],
        outer_error_handler: ErrorHandler | None,
        handled_commands: set[bytes] | None,
    ) -> tuple[int, bool]:
        middlewares = outer_middlewares + tuple(self._middlewares)
        error_handler = (
            self._error_handler
            if self._error_handler is not None
            else outer_error_handler
        )
        matched = 0

        for route in self._routes:
            if route.kind != event.kind:
                continue
            try:
                if not route.predicate(event):
                    continue
            except Exception as exc:
                await self._report_error(BotContext(bot, event), exc, error_handler)
                continue
            command = ""
            args: tuple[str, ...] = ()
            raw_args = ""
            if route.command_prefix is not None:
                parsed = parse_command(event.text, prefix=route.command_prefix)
                if parsed is not None:
                    command, args, raw_args = parsed
            ctx = BotContext(
                bot=bot,
                event=event,
                command=command,
                args=args,
                raw_args=raw_args,
            )
            await self._invoke_chain(
                ctx, route, middlewares, error_handler, handled_commands
            )
            matched += 1
            if route.stop_on_match:
                return matched, True

        for child in self._children:
            child_matched, stopped = await child._dispatch_internal(
                event,
                bot,
                outer_middlewares=middlewares,
                outer_error_handler=error_handler,
                handled_commands=handled_commands,
            )
            matched += child_matched
            if stopped:
                return matched, True

        return matched, False

    @staticmethod
    async def _invoke_chain(
        ctx: BotContext,
        route: _Route,
        middlewares: tuple[Middleware, ...],
        error_handler: ErrorHandler | None,
        handled_commands: set[bytes] | None,
    ) -> None:
        key = None
        if handled_commands is not None and ctx.command:
            key = hashlib.sha256(
                repr((id(route), ctx.command, ctx.raw_args)).encode("utf-8")
            ).digest()
            if key in handled_commands:
                return

        async def terminal() -> None:
            # Chỉ ghi nhận lệnh sau khi predicate và middleware cho phép chạy.
            if handled_commands is not None and key is not None:
                handled_commands.add(key)
            await route.handler(ctx)

        next_call: NextCallable = terminal
        for middleware in reversed(middlewares):
            current_mw = middleware
            downstream = next_call

            async def wrapped(
                mw: Middleware = current_mw,
                nxt: NextCallable = downstream,
            ) -> None:
                called = False

                async def guarded_next() -> None:
                    nonlocal called
                    if called:
                        raise RuntimeError(
                            "Middleware không được gọi next() nhiều lần."
                        )
                    called = True
                    await nxt()

                await mw(ctx, guarded_next)

            next_call = wrapped

        try:
            await next_call()
        except Exception as exc:
            await BotRouter._report_error(ctx, exc, error_handler)

    @staticmethod
    async def _report_error(
        ctx: BotContext, exc: Exception, error_handler: ErrorHandler | None
    ) -> None:
        if error_handler is not None:
            try:
                await error_handler(ctx, exc)
                return
            except Exception:
                _LOGGER.warning("Bot error handler failed for %s", ctx.event.kind)
        _LOGGER.warning("Bot event handler failed for %s", ctx.event.kind)
