"""Hằng số giao thức JSON-RPC và phân loại lỗi kết nối của Go bridge."""

from __future__ import annotations

from typing import Any

from _messaging._bridge_redaction import _redact_bridge_text
from _messaging._reconnect import ReconnectPolicy, classify_connection_error

_BRIDGE_PROTOCOL_VERSION = 1
_BRIDGE_REQUIRED_CAPABILITIES = frozenset(
    {"newClient", "connect", "connectE2EE", "isConnected", "events"}
)
_MESSAGE_SEND_METHODS = frozenset(
    {
        "sendMessage",
        "sendImage",
        "sendFile",
        "sendE2EEMessage",
        "sendE2EESticker",
        "sendE2EEVideo",
        "sendE2EEDocument",
        "sendE2EEAudio",
        "sendE2EEImage",
    }
)
_MUTATING_METHODS = _MESSAGE_SEND_METHODS | {
    # Startup and recovery can create a device store or register a device.
    "newClient",
    "connect",
    "connectE2EE",
    "sendReaction",
    "sendE2EEReaction",
    "editMessage",
    "unsendMessage",
    "editE2EEMessage",
    "unsendE2EEMessage",
    "sendTypingIndicator",
    "markRead",
    "sendE2EETyping",
}
_BRIDGE_STATE_EVENT = "__bridge_state__"
DELIVERY_STATUS_UNKNOWN = "unknown"
# E2EE media uses a separate bridge contract without an explicit ACK status.
_ACK_REQUIRED_METHODS = frozenset(
    {"sendMessage", "sendImage", "sendFile", "sendE2EEMessage"}
)

_FAILURE_CLASS_BY_CODE = {
    "network_disconnected": "network",
    "connection_failed": "network",
    "auth_failed": "auth_required",
    "checkpoint_required": "auth_required",
    "config_invalid": "configuration",
    "device_state_invalid": "configuration",
    "device_state_lost": "device_state_lost",
    "protocol_error": "protocol",
}
_SAFE_BRIDGE_FAILURE_CODES = frozenset(
    {*_FAILURE_CLASS_BY_CODE, "cancelled", "unknown"}
)
_TERMINAL_CONNECTION_ERRORS = frozenset(
    {"auth_required", "configuration", "protocol", "device_state_lost"}
)


class BridgeError(RuntimeError):
    """Bridge trả về `ok:false` hoặc lỗi truyền tải."""


class _BridgeConnectionError(BridgeError):
    """Lỗi kết nối đã chuẩn hóa; không mang raw payload từ bridge."""

    def __init__(
        self,
        failure_code: str,
        *,
        retryable: bool | None = None,
        permanent: bool = False,
    ) -> None:  # Lưu mã lỗi và cờ cho phép thử lại.
        self.failure_code = failure_code
        self.retryable = retryable
        self.permanent = permanent
        super().__init__(f"bridge connection failed ({failure_code})")


def _safe_failure_code(raw_code: object) -> str:  # Đổi mã lỗi không rõ thành unknown.
    # Go omits failureCode while healthy or pending. An explicit, unfamiliar
    # code must not be treated as a pending connection until it times out.
    if raw_code is None or raw_code == "":
        return ""
    if isinstance(raw_code, str) and raw_code in _SAFE_BRIDGE_FAILURE_CODES:
        return raw_code
    return "unknown"


def _bridge_failure_reason(
    failure_code: str, *, retryable: object, permanent: object
) -> str | None:  # Xét mã lỗi và cờ cấm thử lại kết nối.
    """Keep specific terminal reasons and let either flag veto a network retry."""
    reason = _FAILURE_CLASS_BY_CODE.get(failure_code)
    if reason in _TERMINAL_CONNECTION_ERRORS:
        return reason
    if permanent is True or retryable is False:
        return "unknown"
    return reason or ("unknown" if failure_code else None)


_FATAL_REASONS = _TERMINAL_CONNECTION_ERRORS | {
    "retry_exhausted",
    "retry_disabled",
    "unknown",
}


def _safe_fatal_reason(reason: object) -> str:  # Giữ lý do dừng được phép công bố.
    return reason if isinstance(reason, str) and reason in _FATAL_REASONS else "unknown"


def _terminal_event_reason(
    event: dict[str, Any], policy: ReconnectPolicy | None
) -> str | None:  # Xác định lý do buộc ngừng kết nối.
    kind = event.get("type")
    if kind == "bridge_fatal":
        return _safe_fatal_reason(event.get("reason"))
    if kind != "disconnected":
        return None
    data = event.get("data") or {}
    reason = _bridge_failure_reason(
        _safe_failure_code(data.get("failureCode")),
        retryable=data.get("retryable"),
        permanent=data.get("permanent"),
    )
    if reason not in (None, "network"):
        return reason
    if policy is not None and not policy.allows(1):
        return "retry_exhausted" if policy.enabled else "retry_disabled"
    return None


def _validate_bridge_hello(
    hello: dict[str, Any], *, expected_version: str, require_status: bool
) -> None:  # Kiểm tra phiên bản và tính năng của bridge.
    protocol_version = hello.get("protocolVersion")
    if (
        type(protocol_version) is not int
        or protocol_version != _BRIDGE_PROTOCOL_VERSION
    ):
        raise BridgeError("bridge protocol version is incompatible")
    bridge_version = hello.get("bridgeVersion")
    if not isinstance(bridge_version, str) or bridge_version != expected_version:
        raise BridgeError("bridge binary version does not match the Python package")
    raw_capabilities = hello.get("capabilities")
    if not isinstance(raw_capabilities, list) or not all(
        isinstance(item, str) for item in raw_capabilities
    ):
        raise BridgeError("bridge capabilities are invalid")
    missing = _BRIDGE_REQUIRED_CAPABILITIES.difference(raw_capabilities)
    if missing:
        raise BridgeError("bridge is missing required capabilities")
    if require_status and "structuredConnectionStatus" not in raw_capabilities:
        raise BridgeError(
            "bridge capabilities do not include structuredConnectionStatus; "
            "build the bridge from the same source checkout"
        )


def _status_connection_error(
    status: dict[str, Any],
) -> _BridgeConnectionError | None:  # Nhận diện lỗi buộc phải dừng kết nối.
    failure_code = _safe_failure_code(status.get("failureCode"))
    retryable_value = status.get("retryable")
    retryable = retryable_value if isinstance(retryable_value, bool) else None
    permanent = status.get("permanent") is True
    reason = _bridge_failure_reason(
        failure_code, retryable=retryable, permanent=permanent
    )
    if reason is None or reason == "network":
        return None
    return _BridgeConnectionError(
        failure_code or "unknown", retryable=retryable, permanent=permanent
    )


def _decode_bridge_response(
    method: str, resp: dict[str, Any]
) -> dict[str, Any]:  # Kiểm tra phản hồi RPC và xác nhận gửi tin.
    """Validate RPC envelopes and distinguish a send ACK from a local message ID."""
    response_ok = resp.get("ok")
    if response_ok is False:
        retryable = resp.get("retryable")
        permanent = resp.get("permanent") is True
        if "errorCode" in resp or permanent or retryable is False:
            raise _BridgeConnectionError(
                _safe_failure_code(resp.get("errorCode")) or "unknown",
                retryable=retryable if isinstance(retryable, bool) else None,
                permanent=permanent or retryable is False,
            )
        error = resp.get("error")
        detail = error if isinstance(error, str) and error else "unknown"
        raise BridgeError(f"{method}: {detail}")
    if response_ok is not True:
        raise BridgeError(f"{method}: malformed bridge response status")
    data = resp.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise BridgeError(f"{method}: malformed bridge response data")
    if method in _ACK_REQUIRED_METHODS:
        message_id = data.get("messageId")
        if (
            data.get("deliveryStatus") != "acknowledged"
            or not isinstance(message_id, str)
            or not message_id.strip()
        ):
            data["deliveryStatus"] = DELIVERY_STATUS_UNKNOWN
    return data


def _classify_bridge_connection_error(
    error: BaseException,
) -> str:  # Tìm mã lỗi bridge trong chuỗi nguyên nhân.
    """Phân loại theo safe code trước, rồi mới dùng classifier dùng chung."""
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        failure_code = getattr(current, "failure_code", None)
        if isinstance(current, _BridgeConnectionError):
            failure_code = current.failure_code or "unknown"
        elif (
            not isinstance(failure_code, str)
            or failure_code not in _SAFE_BRIDGE_FAILURE_CODES
        ):
            # Other transports use their own reason codes. Still honor a
            # non-retryable wrapper before falling back to the shared classifier.
            failure_code = ""
        reason = _bridge_failure_reason(
            failure_code,
            retryable=getattr(current, "retryable", None),
            permanent=getattr(current, "permanent", False),
        )
        if reason is not None:
            return reason
        explicit_cause = getattr(current, "cause", None)
        current = (
            current.__cause__
            or (explicit_cause if isinstance(explicit_cause, BaseException) else None)
            or current.__context__
        )
    return classify_connection_error(error)


class BridgeStartupError(BridgeError):
    """Một phase startup thất bại; exception gốc nằm trong ``__cause__``."""

    def __init__(
        self, phase: str, cause: BaseException
    ) -> None:  # Gắn tên bước khởi động và che chi tiết nhạy cảm.
        self.phase = phase
        self.cause = cause
        self.cause_type = type(cause).__name__
        detail = _redact_bridge_text(str(cause))
        suffix = f": {detail}" if detail else ""
        super().__init__(
            f"bridge startup phase '{phase}' failed ({self.cause_type}){suffix}"
        )


__all__ = [
    "DELIVERY_STATUS_UNKNOWN",
    "BridgeError",
    "BridgeStartupError",
    "_BRIDGE_PROTOCOL_VERSION",
    "_BRIDGE_REQUIRED_CAPABILITIES",
    "_BRIDGE_STATE_EVENT",
    "_BridgeConnectionError",
    "_FAILURE_CLASS_BY_CODE",
    "_MESSAGE_SEND_METHODS",
    "_MUTATING_METHODS",
    "_SAFE_BRIDGE_FAILURE_CODES",
    "_TERMINAL_CONNECTION_ERRORS",
    "_bridge_failure_reason",
    "_classify_bridge_connection_error",
    "_decode_bridge_response",
    "_safe_failure_code",
    "_safe_fatal_reason",
    "_status_connection_error",
    "_terminal_event_reason",
    "_validate_bridge_hello",
]
