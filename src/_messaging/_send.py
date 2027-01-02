"""
Đường dẫn file:
  src/_messaging/_send.py

Mục đích:
  - Gửi tin nhắn văn bản thông thường.

Cách hoạt động:
  - Nạp dependency/guard cần thiết, thực hiện các async HTTP requests tới API nội bộ hoặc GraphQL của Facebook.
  - Các thao tác request đều phải thông qua httpx.AsyncClient và module _core._utils để bảo đảm an toàn kết nối.
  - Payload gửi đi/nhận về được xử lý JSON cẩn thận, bắt lỗi try-except đầy đủ để tránh crash hệ thống.

File liên quan:
  - src/main.py và các entrypoint khác.
  - Phụ thuộc vào _core._session, _core._utils để khởi tạo và thao tác HTTP.

Author: @m008v (MinhHuyDev)
"""

from __future__ import annotations

import random
import time
from typing import Any

import httpx

from _core._utils import (
    formAll,
    gen_threading_id,
    mainRequests,
    messaging_failure,
    parse_json_response,
    send_request,
    send_request_async,
)

_SEND_URL = "https://www.facebook.com/messaging/send/"
_PROPERTIES = (
    "is_unread",
    "is_cleared",
    "is_forward",
    "is_filtered_content",
    "is_filtered_content_bh",
    "is_filtered_content_account",
    "is_filtered_content_quasar",
    "is_filtered_content_invalid_app",
    "is_spoof_warning",
)
_ATTACHMENT_FIELDS = {
    "gif": "gif_ids",
    "image": "image_ids",
    "video": "video_ids",
    "file": "file_ids",
    "audio": "audio_ids",
}


def _has_id(value: object) -> bool:  # Chấp nhận chuỗi không trống hoặc số nguyên dương.
    if isinstance(value, str):
        return bool(value.strip())
    return type(value) is int and value > 0


def _validate_inputs(
    content: str,
    thread_id: str | int | list[str | int],
    attachment_type: str | None,
    attachment_ids: list[str | int] | None,
    chat_type: str | None,
    reply_message: bool | None,
    message_id: str | None,
) -> None:  # Kiểm tra người nhận, nội dung, tệp và tin gốc.
    if isinstance(thread_id, list):
        if not thread_id or any(not str(item).strip() for item in thread_id):
            raise ValueError("Danh sách người nhận không được rỗng hoặc chứa ID rỗng.")
        if chat_type != "user":
            raise ValueError("Danh sách người nhận chỉ hợp lệ khi typeChat='user'.")
    elif not str(thread_id).strip():
        raise ValueError("threadID không được để trống.")
    if chat_type not in {None, "user"}:
        raise ValueError("typeChat chỉ nhận None hoặc 'user'.")
    if attachment_type is not None and attachment_type not in _ATTACHMENT_FIELDS:
        raise ValueError(
            f"typeAttachment không hợp lệ: {attachment_type}. "
            f"Hỗ trợ: {', '.join(_ATTACHMENT_FIELDS)}."
        )
    if (attachment_type is None) != (attachment_ids is None):
        raise ValueError("typeAttachment và attachmentID phải được truyền cùng nhau.")
    if attachment_ids is not None and (
        not attachment_ids or not all(_has_id(item) for item in attachment_ids)
    ):
        raise ValueError("attachmentID phải chứa ít nhất một ID và mọi ID phải hợp lệ.")
    if not content and attachment_ids is None:
        raise ValueError("Tin nhắn phải có nội dung hoặc attachment.")
    if reply_message and not message_id:
        raise ValueError("messageID là bắt buộc khi replyMessage=True.")


def _build_form(
    dataFB: dict[str, Any],
    content: str,
    thread_id: str | int | list[str | int],
    attachment_type: str | None,
    attachment_id: str | int | list[str | int] | None,
    chat_type: str | None,
    reply_message: bool | None,
    message_id: str | None,
) -> dict[str, Any]:  # Chuẩn bị dữ liệu gửi cho nhóm hoặc cá nhân.
    attachment_ids = (
        attachment_id
        if attachment_id is None or isinstance(attachment_id, list)
        else [attachment_id]
    )
    _validate_inputs(
        content,
        thread_id,
        attachment_type,
        attachment_ids,
        chat_type,
        reply_message,
        message_id,
    )
    data_form = formAll(dataFB, requireGraphql=False)
    data_form.update({property_name: False for property_name in _PROPERTIES})

    if chat_type == "user":
        recipients = thread_id if isinstance(thread_id, list) else [thread_id]
        for index, recipient in enumerate(recipients):
            data_form[f"specific_to_list[{index}]"] = f"fbid:{recipient}"
        data_form[f"specific_to_list[{len(recipients)}]"] = (
            f"fbid:{dataFB['FacebookID']}"
        )
        if len(recipients) == 1:
            data_form["other_user_fbid"] = str(recipients[0])
    else:
        data_form["thread_fbid"] = str(thread_id)

    now_ms = int(time.time() * 1000)
    offline_id = gen_threading_id()
    data_form.update(
        {
            "action_type": "ma-type:user-generated-message",
            "body": content,
            "author": f"fbid:{dataFB['FacebookID']}",
            "timestamp": now_ms,
            "timestamp_absolute": "Today",
            "source": "source:chat:web",
            "source_tags[0]": "source:chat",
            "client_thread_id": f"root:{offline_id}",
            "offline_threading_id": offline_id,
            "message_id": offline_id,
            "threading_id": (
                f"<{now_ms}:{random.randrange(2**32)}-"
                f"{random.randrange(2**31):x}@mail.projektitan.com>"
            ),
            "ephemeral_ttl_mode": "0",
            "manual_retry_cnt": "0",
            "ui_push_phase": "V3",
        }
    )
    if reply_message:
        data_form["replied_to_message_id"] = message_id
    if attachment_type is not None and attachment_ids is not None:
        data_form["has_attachment"] = True
        field = _ATTACHMENT_FIELDS[attachment_type]
        for index, value in enumerate(attachment_ids):
            data_form[f"{field}[{index}]"] = value
    return data_form


def _parse_response(text: str) -> dict[str, Any]:  # Kiểm tra lỗi trước khi nhận ID tin.
    try:
        response = parse_json_response(text, strip_for_loop_prefix=True)
    except ValueError:
        return {
            "error": 1,
            "payload": {"error-description": "Facebook trả về JSON không hợp lệ."},
        }

    failure = messaging_failure(response)
    payload = response.get("payload")
    actions = payload.get("actions") if isinstance(payload, dict) else None
    action = actions[0] if isinstance(actions, list) and actions else None
    if (
        failure is None
        and isinstance(action, dict)
        and _has_id(action.get("message_id"))
    ):
        return {
            "success": 1,
            "payload": {
                "messageID": action["message_id"],
                "timestamp": action.get("timestamp"),
            },
        }

    error = failure or response
    description = error.get("errorDescription")
    if not isinstance(description, str) or not description.strip():
        description = "Facebook không xác nhận tin nhắn đã gửi."
    code = error.get("error")
    return {
        "error": 1,
        "payload": {
            "error-description": description,
            "error-code": code if isinstance(code, (int, str)) else None,
        },
    }


class api:
    """Messenger sender; mỗi lời gọi xây request độc lập và an toàn khi await."""

    def __init__(self) -> None:  # Khởi tạo thuộc tính và nơi lưu kết quả gửi.
        self.properties = list(_PROPERTIES)
        self.results: dict[str, Any] = {}

    def send_blocking(
        self,
        dataFB: dict[str, Any],
        contentSend: str | int,
        threadID: str | int | list[str | int],
        typeAttachment: str | None = None,
        attachmentID: str | int | list[str | int] | None = None,
        typeChat: str | None = None,
        replyMessage: bool | None = None,
        messageID: str | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:  # Gửi tin đồng bộ và lưu kết quả gần nhất.
        form = _build_form(
            dataFB,
            str(contentSend),
            threadID,
            typeAttachment,
            attachmentID,
            typeChat,
            replyMessage,
            messageID,
        )
        response = send_request(
            mainRequests(_SEND_URL, form, dataFB["cookieFacebook"]), client=client
        )
        response.raise_for_status()
        result = _parse_response(response.text)
        self.results = result
        return result

    async def send(
        self,
        dataFB: dict[str, Any],
        contentSend: str | int,
        threadID: str | int | list[str | int],
        typeAttachment: str | None = None,
        attachmentID: str | int | list[str | int] | None = None,
        typeChat: str | None = None,
        replyMessage: bool | None = None,
        messageID: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:  # Gửi tin bất đồng bộ và lưu kết quả gần nhất.
        form = _build_form(
            dataFB,
            str(contentSend),
            threadID,
            typeAttachment,
            attachmentID,
            typeChat,
            replyMessage,
            messageID,
        )
        response = await send_request_async(
            mainRequests(_SEND_URL, form, dataFB["cookieFacebook"]), client=client
        )
        response.raise_for_status()
        result = _parse_response(response.text)
        self.results = result
        return result
