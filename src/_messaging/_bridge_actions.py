"""API mức cao cho các JSON-RPC action của bridge E2EE."""

from __future__ import annotations

import base64
from typing import Any

from _messaging._listening_e2ee import _BridgeProcess
from _messaging._send_e2ee import normalize_chat_jid

_MAX_MEDIA_BYTES = 100 * 1024 * 1024
_MAX_FILENAME_LENGTH = 255


def _validate_thread_id(thread_id: int) -> int:
    if type(thread_id) is not int or not (0 < thread_id < 2**63):
        raise ValueError("thread_id phải là số nguyên dương 64-bit hợp lệ.")
    return thread_id


def _validate_message_id(message_id: str) -> str:
    if (
        not isinstance(message_id, str)
        or not message_id.strip()
        or any(ord(ch) < 32 for ch in message_id)
    ):
        raise ValueError(
            "message_id phải là chuỗi không rỗng, không chứa ký tự điều khiển."
        )
    return message_id


def _validate_filename(filename: str) -> str:
    if not isinstance(filename, str):
        raise ValueError("filename phải là chuỗi.")
    clean = filename.strip()
    if (
        not clean
        or len(clean) > _MAX_FILENAME_LENGTH
        or "/" in clean
        or "\\" in clean
        or "\x00" in clean
        or any(ord(ch) < 32 for ch in clean)
    ):
        raise ValueError(
            "filename không hợp lệ: không được rỗng, chứa ký tự phân tách đường dẫn hoặc điều khiển."
        )
    return clean


def _encode_media_bytes(data: bytes) -> str:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Dữ liệu media phải là bytes không rỗng.")
    if len(data) > _MAX_MEDIA_BYTES:
        raise ValueError("Dữ liệu media vượt quá giới hạn 100 MiB.")
    return base64.b64encode(bytes(data)).decode("ascii")


class BridgeActions:
    def __init__(self, bridge: _BridgeProcess) -> None:
        self._bridge = bridge

    def _call_blocking(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return self._bridge.call_blocking(method, params)

    async def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await self._bridge.call(method, params)

    def send_reaction_blocking(
        self, thread_id: int, message_id: str, emoji: str
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendReaction",
            {
                "threadId": _validate_thread_id(thread_id),
                "messageId": _validate_message_id(message_id),
                "emoji": str(emoji),
            },
        )

    async def send_reaction(
        self, thread_id: int, message_id: str, emoji: str
    ) -> dict[str, Any]:
        return await self._call(
            "sendReaction",
            {
                "threadId": _validate_thread_id(thread_id),
                "messageId": _validate_message_id(message_id),
                "emoji": str(emoji),
            },
        )

    def send_e2ee_reaction_blocking(
        self, chat_jid: str, message_id: str, sender_jid: str, emoji: str
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EEReaction",
            {
                "chatJid": normalize_chat_jid(chat_jid),
                "messageId": _validate_message_id(message_id),
                "senderJid": str(sender_jid),
                "emoji": str(emoji),
            },
        )

    async def send_e2ee_reaction(
        self, chat_jid: str, message_id: str, sender_jid: str, emoji: str
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EEReaction",
            {
                "chatJid": normalize_chat_jid(chat_jid),
                "messageId": _validate_message_id(message_id),
                "senderJid": str(sender_jid),
                "emoji": str(emoji),
            },
        )

    def edit_message_blocking(self, message_id: str, new_text: str) -> dict[str, Any]:
        return self._call_blocking(
            "editMessage", {"messageId": message_id, "newText": new_text}
        )

    async def edit_message(self, message_id: str, new_text: str) -> dict[str, Any]:
        return await self._call(
            "editMessage", {"messageId": message_id, "newText": new_text}
        )

    def unsend_message_blocking(self, message_id: str) -> dict[str, Any]:
        return self._call_blocking("unsendMessage", {"messageId": message_id})

    async def unsend_message(self, message_id: str) -> dict[str, Any]:
        return await self._call("unsendMessage", {"messageId": message_id})

    @staticmethod
    def _e2ee_message_params(
        chat_jid: str, message_id: str, new_text: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "chatJid": normalize_chat_jid(chat_jid),
            "messageId": message_id,
        }
        if new_text is not None:
            params["newText"] = new_text
        return params

    def edit_e2ee_message_blocking(
        self, chat_jid: str, message_id: str, new_text: str
    ) -> dict[str, Any]:
        return self._call_blocking(
            "editE2EEMessage",
            self._e2ee_message_params(chat_jid, message_id, new_text),
        )

    async def edit_e2ee_message(
        self, chat_jid: str, message_id: str, new_text: str
    ) -> dict[str, Any]:
        return await self._call(
            "editE2EEMessage",
            self._e2ee_message_params(chat_jid, message_id, new_text),
        )

    def unsend_e2ee_message_blocking(
        self, chat_jid: str, message_id: str
    ) -> dict[str, Any]:
        return self._call_blocking(
            "unsendE2EEMessage", self._e2ee_message_params(chat_jid, message_id)
        )

    async def unsend_e2ee_message(
        self, chat_jid: str, message_id: str
    ) -> dict[str, Any]:
        return await self._call(
            "unsendE2EEMessage", self._e2ee_message_params(chat_jid, message_id)
        )

    def send_typing_indicator_blocking(
        self,
        thread_id: int,
        is_typing: bool,
        is_group: bool = False,
        thread_type: int = 1,
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendTypingIndicator",
            {
                "threadId": thread_id,
                "isTyping": is_typing,
                "isGroup": is_group,
                "threadType": thread_type,
            },
        )

    async def send_typing_indicator(
        self,
        thread_id: int,
        is_typing: bool,
        is_group: bool = False,
        thread_type: int = 1,
    ) -> dict[str, Any]:
        return await self._call(
            "sendTypingIndicator",
            {
                "threadId": thread_id,
                "isTyping": is_typing,
                "isGroup": is_group,
                "threadType": thread_type,
            },
        )

    def mark_read_blocking(self, thread_id: int, watermark_ts: int) -> dict[str, Any]:
        return self._call_blocking(
            "markRead", {"threadId": thread_id, "watermarkTs": watermark_ts}
        )

    async def mark_read(self, thread_id: int, watermark_ts: int) -> dict[str, Any]:
        return await self._call(
            "markRead", {"threadId": thread_id, "watermarkTs": watermark_ts}
        )

    def send_e2ee_typing_blocking(
        self, chat_jid: str, is_typing: bool
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EETyping",
            {"chatJid": normalize_chat_jid(chat_jid), "isTyping": is_typing},
        )

    async def send_e2ee_typing(self, chat_jid: str, is_typing: bool) -> dict[str, Any]:
        return await self._call(
            "sendE2EETyping",
            {"chatJid": normalize_chat_jid(chat_jid), "isTyping": is_typing},
        )

    @staticmethod
    def _audio_params(
        chat_jid: str,
        data: bytes,
        mime_type: str,
        duration: int,
        ptt: bool,
        reply_to_id: str,
        reply_to_sender_jid: str,
    ) -> dict[str, Any]:
        return {
            "chatJid": normalize_chat_jid(chat_jid),
            "data": _encode_media_bytes(data),
            "mimeType": mime_type,
            "duration": duration,
            "ptt": ptt,
            "replyToId": reply_to_id,
            "replyToSenderJid": reply_to_sender_jid,
        }

    def send_e2ee_audio_blocking(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "audio/ogg; codecs=opus",
        duration: int = 0,
        ptt: bool = True,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EEAudio",
            self._audio_params(
                chat_jid,
                data,
                mime_type,
                duration,
                ptt,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    async def send_e2ee_audio(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "audio/ogg; codecs=opus",
        duration: int = 0,
        ptt: bool = True,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EEAudio",
            self._audio_params(
                chat_jid,
                data,
                mime_type,
                duration,
                ptt,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    @staticmethod
    def _image_params(
        chat_jid: str,
        data: bytes,
        mime_type: str,
        caption: str,
        width: int,
        height: int,
        reply_to_id: str,
        reply_to_sender_jid: str,
    ) -> dict[str, Any]:
        return {
            "chatJid": normalize_chat_jid(chat_jid),
            "data": _encode_media_bytes(data),
            "mimeType": mime_type,
            "caption": caption,
            "width": width,
            "height": height,
            "replyToId": reply_to_id,
            "replyToSenderJid": reply_to_sender_jid,
        }

    def send_e2ee_image_blocking(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "image/jpeg",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EEImage",
            self._image_params(
                chat_jid,
                data,
                mime_type,
                caption,
                width,
                height,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    async def send_e2ee_image(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "image/jpeg",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EEImage",
            self._image_params(
                chat_jid,
                data,
                mime_type,
                caption,
                width,
                height,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    @staticmethod
    def _regular_image_params(
        thread_id: int,
        data: bytes,
        filename: str,
        caption: str,
        reply_to_id: str,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": _validate_thread_id(thread_id),
            "data": _encode_media_bytes(data),
            "filename": _validate_filename(filename),
            "caption": caption,
        }
        if reply_to_id:
            params["replyToId"] = reply_to_id
        return params

    def send_image_blocking(
        self,
        thread_id: int,
        data: bytes,
        filename: str = "image.jpg",
        caption: str = "",
        reply_to_id: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendImage",
            self._regular_image_params(thread_id, data, filename, caption, reply_to_id),
        )

    async def send_image(
        self,
        thread_id: int,
        data: bytes,
        filename: str = "image.jpg",
        caption: str = "",
        reply_to_id: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendImage",
            self._regular_image_params(thread_id, data, filename, caption, reply_to_id),
        )

    @staticmethod
    def _regular_file_params(
        thread_id: int,
        data: bytes,
        filename: str,
        mime_type: str,
        caption: str,
        reply_to_id: str,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": _validate_thread_id(thread_id),
            "data": _encode_media_bytes(data),
            "filename": _validate_filename(filename),
            "mimeType": mime_type,
            "caption": caption,
        }
        if reply_to_id:
            params["replyToId"] = reply_to_id
        return params

    def send_file_blocking(
        self,
        thread_id: int,
        data: bytes,
        filename: str,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply_to_id: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendFile",
            self._regular_file_params(
                thread_id, data, filename, mime_type, caption, reply_to_id
            ),
        )

    async def send_file(
        self,
        thread_id: int,
        data: bytes,
        filename: str,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply_to_id: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendFile",
            self._regular_file_params(
                thread_id, data, filename, mime_type, caption, reply_to_id
            ),
        )

    @staticmethod
    def _e2ee_document_params(
        chat_jid: str,
        data: bytes,
        filename: str,
        mime_type: str,
        reply_to_id: str,
        reply_to_sender_jid: str,
    ) -> dict[str, Any]:
        return {
            "chatJid": normalize_chat_jid(chat_jid),
            "data": _encode_media_bytes(data),
            "filename": _validate_filename(filename),
            "mimeType": mime_type,
            "replyToId": reply_to_id,
            "replyToSenderJid": reply_to_sender_jid,
        }

    def send_e2ee_document_blocking(
        self,
        chat_jid: str,
        data: bytes,
        filename: str,
        mime_type: str = "application/octet-stream",
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EEDocument",
            self._e2ee_document_params(
                chat_jid,
                data,
                filename,
                mime_type,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    async def send_e2ee_document(
        self,
        chat_jid: str,
        data: bytes,
        filename: str,
        mime_type: str = "application/octet-stream",
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EEDocument",
            self._e2ee_document_params(
                chat_jid,
                data,
                filename,
                mime_type,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    @staticmethod
    def _e2ee_video_params(
        chat_jid: str,
        data: bytes,
        mime_type: str,
        caption: str,
        width: int,
        height: int,
        duration: int,
        reply_to_id: str,
        reply_to_sender_jid: str,
    ) -> dict[str, Any]:
        return {
            "chatJid": normalize_chat_jid(chat_jid),
            "data": _encode_media_bytes(data),
            "mimeType": mime_type,
            "caption": caption,
            "width": width,
            "height": height,
            "duration": duration,
            "replyToId": reply_to_id,
            "replyToSenderJid": reply_to_sender_jid,
        }

    def send_e2ee_video_blocking(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "video/mp4",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        duration: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EEVideo",
            self._e2ee_video_params(
                chat_jid,
                data,
                mime_type,
                caption,
                width,
                height,
                duration,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    async def send_e2ee_video(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "video/mp4",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        duration: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EEVideo",
            self._e2ee_video_params(
                chat_jid,
                data,
                mime_type,
                caption,
                width,
                height,
                duration,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    @staticmethod
    def _e2ee_sticker_params(
        chat_jid: str,
        data: bytes,
        mime_type: str,
        width: int,
        height: int,
        reply_to_id: str,
        reply_to_sender_jid: str,
    ) -> dict[str, Any]:
        return {
            "chatJid": normalize_chat_jid(chat_jid),
            "data": _encode_media_bytes(data),
            "mimeType": mime_type,
            "width": width,
            "height": height,
            "replyToId": reply_to_id,
            "replyToSenderJid": reply_to_sender_jid,
        }

    def send_e2ee_sticker_blocking(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "image/webp",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return self._call_blocking(
            "sendE2EESticker",
            self._e2ee_sticker_params(
                chat_jid,
                data,
                mime_type,
                width,
                height,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    async def send_e2ee_sticker(
        self,
        chat_jid: str,
        data: bytes,
        mime_type: str = "image/webp",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        return await self._call(
            "sendE2EESticker",
            self._e2ee_sticker_params(
                chat_jid,
                data,
                mime_type,
                width,
                height,
                reply_to_id,
                reply_to_sender_jid,
            ),
        )

    def download_media_blocking(self, url: str) -> bytes:
        result = self._call_blocking("downloadMedia", {"url": url})
        return base64.b64decode(result["data"], validate=True)

    async def download_media(self, url: str) -> bytes:
        result = await self._call("downloadMedia", {"url": url})
        return base64.b64decode(result["data"], validate=True)

    @staticmethod
    def _download_e2ee_params(
        direct_path: str,
        media_key: str,
        media_sha256: str,
        media_enc_sha256: str,
        media_type: str,
        mime_type: str,
        file_size: int,
    ) -> dict[str, Any]:
        return {
            "directPath": direct_path,
            "mediaKey": media_key,
            "mediaSha256": media_sha256,
            "mediaEncSha256": media_enc_sha256,
            "mediaType": media_type,
            "mimeType": mime_type,
            "fileSize": file_size,
        }

    @staticmethod
    def _decode_media_result(result: dict[str, Any]) -> dict[str, Any]:
        if isinstance(result.get("data"), str):
            result = dict(result)
            result["data"] = base64.b64decode(result["data"], validate=True)
        return result

    def download_e2ee_media_blocking(
        self,
        direct_path: str,
        media_key: str,
        media_sha256: str,
        media_enc_sha256: str,
        media_type: str,
        mime_type: str,
        file_size: int,
    ) -> dict[str, Any]:
        result = self._call_blocking(
            "downloadE2EEMedia",
            self._download_e2ee_params(
                direct_path,
                media_key,
                media_sha256,
                media_enc_sha256,
                media_type,
                mime_type,
                file_size,
            ),
        )
        return self._decode_media_result(result)

    async def download_e2ee_media(
        self,
        direct_path: str,
        media_key: str,
        media_sha256: str,
        media_enc_sha256: str,
        media_type: str,
        mime_type: str,
        file_size: int,
    ) -> dict[str, Any]:
        result = await self._call(
            "downloadE2EEMedia",
            self._download_e2ee_params(
                direct_path,
                media_key,
                media_sha256,
                media_enc_sha256,
                media_type,
                mime_type,
                file_size,
            ),
        )
        return self._decode_media_result(result)
