"""Đọc các delta từ /t_ms và dựng yêu cầu đồng bộ hàng đợi Messenger."""

from __future__ import annotations

import json
from typing import Any

from _core._console import safe_print as _safe_print


def decode_sync_payload(
    raw: bytes,
) -> (
    tuple[dict[str, Any], str | None] | None
):  # Kiểm tra lô tin và trích token đồng bộ.
    """Kiểm tra cả lô trước khi phát tin hoặc thay đổi trạng thái đồng bộ."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _safe_print("Không thể giải mã dữ liệu MQTT trên /t_ms.")
        return None

    if not isinstance(payload, dict):
        _safe_print("Bỏ qua dữ liệu MQTT vì payload không phải JSON object.")
        return None
    deltas = payload.get("deltas")
    if deltas is not None and not isinstance(deltas, list):
        _safe_print("Bỏ qua dữ liệu MQTT vì trường deltas không phải danh sách.")
        return None
    sync_token: str | None = None
    if "syncToken" in payload and "firstDeltaSeqId" in payload:
        sync_token = payload.get("syncToken")
        if not isinstance(sync_token, str) or not sync_token:
            _safe_print("Bỏ qua dữ liệu MQTT vì syncToken không hợp lệ.")
            return None
    return payload, sync_token


def fresh_body_results() -> dict[str, Any]:  # Tạo bộ trường mặc định cho một tin mới.
    return {
        "body": None,
        "timestamp": 0,
        "userID": 0,
        "messageID": None,
        "replyToID": 0,
        "type": None,
        "attachments": {"id": 0, "url": None},
    }


def body_from_delta(delta: object) -> dict[str, Any] | None:  # Lấy tin và tệp đầu tiên.
    if not isinstance(delta, dict):
        return None
    metadata = delta.get("messageMetadata")
    if not isinstance(metadata, dict):
        return None

    thread_key = metadata.get("threadKey")
    if not isinstance(thread_key, dict):
        return None
    other_user_id = thread_key.get("otherUserFbId")
    body = fresh_body_results()
    body.update(
        {
            "body": delta.get("body"),
            "timestamp": metadata.get("timestamp", 0),
            "userID": metadata.get("actorFbId", 0),
            "messageID": metadata.get("messageId"),
            "replyToID": (
                other_user_id
                if other_user_id is not None
                else thread_key.get("threadFbId", 0)
            ),
            "type": "user" if other_user_id is not None else "thread",
        }
    )
    attachments = delta.get("attachments")
    if (
        isinstance(attachments, list)
        and attachments
        and isinstance(attachments[0], dict)
    ):
        attachment = attachments[0]
        body["attachments"]["id"] = attachment.get("fbid", 0)
        mercury = attachment.get("mercury")
        blob = mercury.get("blob_attachment") if isinstance(mercury, dict) else None
        preview = blob.get("preview") if isinstance(blob, dict) else None
        if isinstance(preview, dict):
            body["attachments"]["url"] = preview.get("uri")
    return body


def sync_request(
    facebook_id: object, seq_id: int, sync_token: str | None
) -> tuple[str, dict[str, object]]:  # Chọn tạo hàng đợi hoặc lấy thay đổi theo token.
    queue: dict[str, object] = {
        "sync_api_version": 10,
        "max_deltas_able_to_process": 1000,
        "delta_batch_size": 500,
        "encoding": "JSON",
        "entity_fbid": facebook_id,
        "orca_version": "1.2.0",
    }
    if sync_token is None:
        topic = "/messenger_sync_create_queue"
        queue["initial_titan_sequence_id"] = seq_id
        queue["device_params"] = None
    else:
        topic = "/messenger_sync_get_diffs"
        queue["last_seq_id"] = seq_id
        queue["sync_token"] = sync_token
    return topic, queue
