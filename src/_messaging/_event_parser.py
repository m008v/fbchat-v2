"""Chuyển sự kiện từ bridge Go thành dữ liệu dùng cho bot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import islice

from _messaging._bot_events import BotAttachment, BotEvent, EventKind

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
_MAX_INT64 = 2**63


def _positive_int64(value: object) -> int | None:  # Chỉ nhận số nguyên int64 dương.
    if type(value) is int and 0 < value < _MAX_INT64:
        return value
    return None


def _non_negative_int(value: object) -> int:  # Giữ số nguyên không âm, mặc định là 0.
    if type(value) is int and value >= 0:
        return value
    return 0


def _optional_float(value: object) -> float | None:  # Đổi số sang float, bỏ qua bool.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _clean_str(value: object) -> str:  # Thay giá trị không phải chuỗi bằng chuỗi rỗng.
    return value if isinstance(value, str) else ""


def _parse_receipt_ids(
    raw: object,
) -> tuple[str, ...]:  # Lọc ID biên nhận lỗi hoặc trùng.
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


def _sender_str(value: object) -> str:  # Chuẩn hóa ID người gửi thành chuỗi.
    if isinstance(value, str):
        return value.strip()
    if type(value) is int and value > 0:
        return str(value)
    return ""


def _valid_chat_jid(value: object) -> str | None:  # Kiểm tra định dạng JID hội thoại.
    if (
        isinstance(value, str)
        and "@" in value
        and value.strip() == value
        and not any(ch.isspace() or ord(ch) < 32 for ch in value)
    ):
        return value
    return None


def _parse_attachments(raw: object) -> tuple[BotAttachment, ...]:  # Đọc tệp đính kèm.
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


@dataclass(slots=True, repr=False)
class _BridgeEventParser:
    account: str
    data: dict[str, object]
    envelope_ts: int
    actor: str
    include_self: bool

    def _skip_sender(
        self, sender_id: str = "", sender_jid: str = ""
    ) -> bool:  # Lọc sự kiện của chính bot theo ID hoặc JID.
        if self.include_self or not self.actor:
            return False
        if sender_id == self.actor:
            return True
        if not sender_jid:
            return False
        jid_user = sender_jid.partition("@")[0].partition(":")[0]
        return jid_user == self.actor

    def _timestamp(self) -> int:  # Dùng giờ của gói nếu thiếu mốc sự kiện.
        return _non_negative_int(self.data.get("timestampMs")) or self.envelope_ts

    def _chat_target(self, *, e2ee: bool) -> int | str | None:  # Chọn JID hoặc ID đích.
        if e2ee:
            return _valid_chat_jid(self.data.get("chatJid"))
        return _positive_int64(self.data.get("threadId"))

    def _thread_target(self) -> int | str | None:  # Đọc ID hoặc JID từ trường threadId.
        # Khi sửa hoặc thu hồi tin nhắn, bridge đặt cả ID và JID vào threadId.
        thread = self.data.get("threadId")
        if isinstance(thread, str):
            return _valid_chat_jid(thread)
        return _positive_int64(thread)

    def message(self, *, e2ee: bool) -> BotEvent | None:  # Đọc tin văn bản hoặc có tệp.
        data = self.data
        sender_id = _sender_str(data.get("senderId"))
        sender_jid = _clean_str(data.get("senderJid"))
        if not sender_id and not sender_jid:
            return None
        if self._skip_sender(sender_id, sender_jid):
            return None
        message_id = _clean_str(data.get("id"))
        if not message_id:
            return None
        text = _clean_str(data.get("text"))
        attachments = _parse_attachments(data.get("attachments"))
        if not text.strip() and not attachments:
            return None

        target = self._chat_target(e2ee=e2ee)
        if target is None:
            return None

        reply_raw = data.get("replyTo")
        reply_to_id = ""
        reply_to_text = ""
        if isinstance(reply_raw, dict):
            reply_to_id = _clean_str(reply_raw.get("messageId"))
            reply_to_text = _clean_str(reply_raw.get("text"))

        return BotEvent(
            account=self.account,
            kind="message",
            target=target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            text=text,
            attachments=attachments,
            reply_to_id=reply_to_id,
            reply_to_text=reply_to_text,
            timestamp_ms=self._timestamp(),
            thread_name=_clean_str(data.get("threadName")),
            thread_type=_non_negative_int(data.get("threadType")),
            e2ee=e2ee,
        )

    def reaction(self, *, e2ee: bool) -> BotEvent | None:  # Đọc thay đổi cảm xúc.
        data = self.data
        sender_id = _sender_str(data.get("senderId") if e2ee else data.get("actorId"))
        sender_jid = _clean_str(data.get("senderJid"))
        if self._skip_sender(sender_id, sender_jid):
            return None
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        target = self._chat_target(e2ee=e2ee)
        if target is None:
            return None
        return BotEvent(
            account=self.account,
            kind="reaction",
            target=target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            emoji=_clean_str(data.get("reaction")),
            timestamp_ms=self._timestamp(),
            e2ee=e2ee,
        )

    def edit(self) -> BotEvent | None:  # Trích nội dung mới và số lần sửa tin.
        data = self.data
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        target = self._thread_target()
        is_e2ee = bool(data.get("isE2EE")) or isinstance(target, str)
        if is_e2ee and not isinstance(target, str):
            return None
        sender_id = _sender_str(data.get("senderId"))
        sender_jid = _valid_chat_jid(data.get("senderJid")) or ""
        if self._skip_sender(sender_id, sender_jid):
            return None
        return BotEvent(
            account=self.account,
            kind="edit",
            target=target,
            message_id=message_id,
            sender_id=sender_id,
            sender_jid=sender_jid,
            text=_clean_str(data.get("newText")),
            edit_count=_non_negative_int(data.get("editCount")),
            timestamp_ms=self._timestamp(),
            e2ee=is_e2ee,
        )

    def unsend(self) -> BotEvent | None:  # Xác định tin bị thu hồi và hội thoại.
        data = self.data
        message_id = _clean_str(data.get("messageId"))
        if not message_id:
            return None
        target = self._thread_target()
        if target is None:
            return None
        is_e2ee = bool(data.get("isE2EE")) or isinstance(target, str)
        return BotEvent(
            account=self.account,
            kind="unsend",
            target=target,
            message_id=message_id,
            timestamp_ms=self.envelope_ts,
            e2ee=is_e2ee,
        )

    def typing(self) -> BotEvent | None:  # Đọc trạng thái gõ trong hội thoại thường.
        data = self.data
        sender_id = _sender_str(data.get("senderId"))
        if self._skip_sender(sender_id):
            return None
        target = _positive_int64(data.get("threadId"))
        if target is None:
            return None
        return BotEvent(
            account=self.account,
            kind="typing",
            target=target,
            sender_id=sender_id,
            is_typing=bool(data.get("isTyping")),
            timestamp_ms=self.envelope_ts,
            e2ee=False,
        )

    def read_receipt(self) -> BotEvent | None:  # Lấy người đọc và mốc đã đọc.
        data = self.data
        sender_id = _sender_str(data.get("readerId"))
        if self._skip_sender(sender_id):
            return None
        target = _positive_int64(data.get("threadId"))
        if target is None:
            return None
        return BotEvent(
            account=self.account,
            kind="read_receipt",
            receipt_type="read",
            target=target,
            sender_id=sender_id,
            watermark_ts=_non_negative_int(data.get("readWatermarkTimestampMs")),
            timestamp_ms=self._timestamp(),
            e2ee=False,
        )

    def e2ee_receipt(self) -> BotEvent | None:  # Phân loại biên nhận E2EE.
        data = self.data
        receipt_type = data.get("type")
        if not isinstance(receipt_type, str):
            return None
        receipt_kind = _E2EE_RECEIPT_KINDS.get(receipt_type)
        if receipt_kind is None:
            return None
        sender_jid = _clean_str(data.get("sender"))
        if not self.include_self and receipt_type in _SELF_RECEIPT_TYPES:
            return None
        if self._skip_sender(sender_jid=sender_jid):
            return None
        target = _valid_chat_jid(data.get("chat"))
        if target is None:
            return None
        message_ids = _parse_receipt_ids(data.get("messageIds"))
        if not message_ids:
            return None
        return BotEvent(
            account=self.account,
            kind=receipt_kind,
            receipt_type="delivered" if receipt_type == "" else receipt_type,
            target=target,
            message_id=message_ids[0],
            message_ids=message_ids,
            sender_jid=sender_jid,
            timestamp_ms=self.envelope_ts,
            e2ee=True,
        )


def parse_bridge_event(
    account: str,
    event: dict[str, object],
    *,
    actor: str = "",
    include_self: bool = False,
) -> BotEvent | None:  # Chọn bộ phân tích theo loại sự kiện bridge.
    """Chuyển raw event từ bridge Go thành `BotEvent` bất biến, an toàn."""
    kind = event.get("type")
    data = event.get("data")
    if not isinstance(kind, str) or not isinstance(data, dict):
        return None
    parser = _BridgeEventParser(
        account=account,
        data=data,
        envelope_ts=_non_negative_int(event.get("timestamp")),
        actor=actor,
        include_self=include_self,
    )
    if kind in ("message", "e2eeMessage"):
        return parser.message(e2ee=kind == "e2eeMessage")
    if kind in ("reaction", "e2eeReaction"):
        return parser.reaction(e2ee=kind == "e2eeReaction")
    if kind == "messageEdit":
        return parser.edit()
    if kind == "messageUnsend":
        return parser.unsend()
    if kind == "typing":
        return parser.typing()
    if kind == "readReceipt":
        return parser.read_receipt()
    if kind == "e2eeReceipt":
        return parser.e2ee_receipt()
    return None
