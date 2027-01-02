"""Dữ liệu bất biến mà bot nhận từ Messenger và E2EE."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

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
    def is_e2ee_downloadable(self) -> bool:  # Kiểm tra dữ liệu cần để tải tệp E2EE.
        return bool(
            self.direct_path
            and self.media_key
            and self.media_sha256
            and self.media_enc_sha256
        )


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
    def e2ee(self) -> bool:  # Nhận diện E2EE qua đích dạng chuỗi.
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
    def has_text(self) -> bool:  # Loại trừ văn bản chỉ chứa khoảng trắng.
        return bool(self.text.strip())

    @property
    def has_attachments(self) -> bool:  # Kiểm tra sự kiện có tệp đính kèm.
        return bool(self.attachments)

    @property
    def is_unreaction(self) -> bool:  # Nhận diện sự kiện gỡ cảm xúc.
        return self.kind == "reaction" and not self.emoji

    def to_bot_message(self) -> BotMessage | None:  # Giữ tin văn bản cho callback cũ.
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
