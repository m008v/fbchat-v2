"""Ngữ cảnh cho handler và các thao tác bot có thể thực hiện trên sự kiện."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from _messaging._bot_events import BotAttachment, BotEvent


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
