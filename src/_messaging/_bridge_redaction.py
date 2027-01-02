"""Che thông tin nhạy cảm trong log/lỗi và kiểm tra hợp đồng event từ Go bridge."""

from __future__ import annotations

import json
import re
from typing import Any, TypeGuard

_BRIDGE_REDACTED = "<redacted>"
_BRIDGE_COOKIE_PATTERN = re.compile(
    r"(?i)\b(c_user|xs|fr|datr|sb|presence|access_token)=([^;\s]+)"
)
_BRIDGE_JID_PATTERN = re.compile(
    r"\b[0-9]{5,}:[0-9]+@[A-Za-z0-9._-]+\b|\b[0-9]{5,}@[A-Za-z0-9._-]+\b"
)
_BRIDGE_LONG_ID_PATTERN = re.compile(r"\b[0-9]{7,}\b")
_BRIDGE_UUID_PATTERN = re.compile(
    r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b"
)
_BRIDGE_URL_QUERY_PATTERN = re.compile(r"(https?://[^\s?\"']+)\?[^\s\"']+")
_BRIDGE_PROXY_CREDENTIALS_PATTERN = re.compile(
    r"(?i)((?:https?|socks5)://)[^/\s@\"']+@"
)
_BRIDGE_SENSITIVE_KV_PATTERN = re.compile(
    r"(?i)([\"']?(?:cookie|cookies|cookieFacebook|access_token|token|secret|"
    r"authorization|id|(?!(?:database_id|stream_id)\b)[A-Za-z][A-Za-z0-9_-]*id|"
    r"fbid|facebook_id|user_id|sender_id|thread_id|message_id|"
    r"chat_jid|sender_jid|jid|device_id|registration_id|epoch_id|session_id|"
    r"name|thread_name|threadname|sender_name|sendername|user_name|username|"
    r"display_name|displayname|url|image_url|imageurl|profile_url|profileurl|"
    r"attachments|"
    r"cursor|new_cursor|current_cursor|last_applied_cursor|payload|body|text|"
    r"content|raw|request|response|data|val|value|config|configs|sync_params|"
    r"database|block_response|full_block|ptks|key|prekey|identity|identity_key|"
    r"signature|registration|routing_info)"
    r"[\"']?\s*[:=]\s*)([^,}\]]+)"
)
_BRIDGE_CONSOLE_SENSITIVE_FIELD_START_PATTERN = re.compile(
    r"\b((?:cookie|cookies|cookieFacebook|access_token|token|secret|"
    r"authorization|id|(?!(?:database_id|stream_id)\b)[A-Za-z][A-Za-z0-9_-]*id|"
    r"fbid|facebook_id|user_id|sender_id|thread_id|message_id|"
    r"chat_jid|sender_jid|jid|device_id|registration_id|epoch_id|session_id|"
    r"name|thread_name|threadname|sender_name|sendername|user_name|username|"
    r"display_name|displayname|url|image_url|imageurl|profile_url|profileurl|"
    r"attachments|"
    r"[A-Za-z0-9_-]*cursor[A-Za-z0-9_-]*|payload|body|text|content|raw|request|"
    r"response|data|val|value|config|configs|database|sync_params|block_response|"
    r"full_block|ptks|key|prekey|identity|identity_key|signature|registration|"
    r"routing_info))(\s*=\s*)",
    re.IGNORECASE,
)
_BRIDGE_DATABASE_ID_PATTERN = re.compile(r"\bdatabase_id=(-?\d+)\b")
_BRIDGE_XML_TAG_PATTERN = re.compile(r"</?[A-Za-z][^>]*>")

_SENSITIVE_EXACT_KEYS = frozenset(
    {
        "id",
        "fbid",
        "facebookid",
        "userid",
        "senderid",
        "threadid",
        "messageid",
        "chatjid",
        "senderjid",
        "jid",
        "deviceid",
        "registrationid",
        "epochid",
        "sessionid",
        "name",
        "threadname",
        "sendername",
        "username",
        "displayname",
        "url",
        "imageurl",
        "profileurl",
        "attachments",
        "payload",
        "body",
        "text",
        "content",
        "raw",
        "request",
        "response",
        "data",
        "val",
        "value",
        "config",
        "configs",
        "database",
        "syncparams",
        "blockresponse",
        "fullblock",
        "ptks",
        "key",
        "identity",
        "identitykey",
        "signature",
        "registration",
        "routinginfo",
    }
)


def _is_sensitive_bridge_log_key(key: str) -> bool:  # Nhận diện tên trường nhạy cảm.
    """Kiểm tra tên trường JSON/log có chứa thông tin nhạy cảm cần che hay không."""
    normalized = key.lower().replace("_", "").replace("-", "")
    if normalized.endswith("id") and normalized not in {"databaseid", "streamid"}:
        return True
    if any(
        marker in normalized
        for marker in (
            "cookie",
            "token",
            "secret",
            "password",
            "authorization",
            "proxy",
        )
    ):
        return True
    if "cursor" in normalized or "prekey" in normalized:
        return True
    return normalized in _SENSITIVE_EXACT_KEYS


def _redact_bridge_log_value(
    value: Any, *, key: str | None = None
) -> Any:  # Che dữ liệu nhạy cảm trong các lớp JSON.
    """Che đệ quy các giá trị nhạy cảm trong cấu trúc JSON log của bridge."""
    if key is not None and _is_sensitive_bridge_log_key(key):
        return _BRIDGE_REDACTED
    if isinstance(value, dict):
        return {
            str(nested_key): _redact_bridge_log_value(nested_value, key=str(nested_key))
            for nested_key, nested_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_bridge_log_value(item) for item in value]
    if isinstance(value, str):
        return _redact_bridge_text_fallback(value)
    return value


def _redact_bridge_text_fallback(value: str) -> str:  # Che dữ liệu riêng trong văn bản.
    """Che cookie, JID, UUID, URL query, thông tin proxy và key/value trên chuỗi thô."""
    xml_tag = _BRIDGE_XML_TAG_PATTERN.search(value)
    if xml_tag is not None:
        return _BRIDGE_REDACTED
    value = _BRIDGE_COOKIE_PATTERN.sub(
        lambda match: f"{match.group(1)}={_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_URL_QUERY_PATTERN.sub(
        lambda match: f"{match.group(1)}?{_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_PROXY_CREDENTIALS_PATTERN.sub(
        lambda match: f"{match.group(1)}{_BRIDGE_REDACTED}@", value
    )
    sensitive_field = _BRIDGE_CONSOLE_SENSITIVE_FIELD_START_PATTERN.search(value)
    if sensitive_field is not None:
        database_id = _BRIDGE_DATABASE_ID_PATTERN.search(
            value, pos=sensitive_field.end()
        )
        safe_suffix = (
            f" database_id={database_id.group(1)}" if database_id is not None else ""
        )
        return (
            f"{value[: sensitive_field.start()]}{sensitive_field.group(1)}="
            f"{_BRIDGE_REDACTED}{safe_suffix}"
        )
    value = _BRIDGE_SENSITIVE_KV_PATTERN.sub(
        lambda match: f"{match.group(1)}{_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_JID_PATTERN.sub(_BRIDGE_REDACTED, value)
    value = _BRIDGE_UUID_PATTERN.sub(_BRIDGE_REDACTED, value)
    return _BRIDGE_LONG_ID_PATTERN.sub(_BRIDGE_REDACTED, value)


def _redact_bridge_text(value: object) -> str:  # Che dữ liệu riêng trong JSON và log.
    """Chuẩn hóa chuỗi hoặc JSON từ bridge sau khi đã che toàn bộ bí mật."""
    text = str(value)
    try:
        decoded = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return _redact_bridge_text_fallback(text)
    return json.dumps(
        _redact_bridge_log_value(decoded),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _format_exception_chain(error: BaseException) -> str:  # Ghép chuỗi lỗi đã lọc.
    """Định dạng chuỗi nguyên nhân lỗi đã che thông tin nhạy cảm."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        detail = _redact_bridge_text(str(current))
        parts.append(
            f"{type(current).__name__}: {detail}" if detail else type(current).__name__
        )
        if current.__cause__ is not None:
            current = current.__cause__
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            current = None
    return " <- ".join(parts)


def _is_valid_bridge_event(
    event: object,
) -> TypeGuard[dict[str, Any]]:  # Kiểm tra cấu trúc sự kiện trước khi gọi callback.
    """Validate the JSON event contract before it reaches user callbacks."""
    if not isinstance(event, dict):
        return False
    event_type = event.get("type")
    timestamp = event.get("timestamp")
    data = event.get("data")
    return (
        isinstance(event_type, str)
        and bool(event_type)
        and "data" in event
        and (data is None or isinstance(data, dict))
        and type(timestamp) is int
        and timestamp >= 0
    )


__all__ = [
    "_BRIDGE_REDACTED",
    "_format_exception_chain",
    "_is_sensitive_bridge_log_key",
    "_is_valid_bridge_event",
    "_redact_bridge_log_value",
    "_redact_bridge_text",
    "_redact_bridge_text_fallback",
]
