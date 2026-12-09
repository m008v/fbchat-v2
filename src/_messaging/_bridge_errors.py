"""Hằng số giao thức JSON-RPC và phân loại lỗi kết nối của Go bridge."""

from __future__ import annotations

from _messaging._bridge_redaction import _redact_bridge_text
from _messaging._reconnect import classify_connection_error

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
_BRIDGE_STATE_EVENT = "__bridge_state__"
DELIVERY_STATUS_UNKNOWN = "unknown"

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
    ) -> None:
        self.failure_code = failure_code
        self.retryable = retryable
        self.permanent = permanent
        super().__init__(f"bridge connection failed ({failure_code})")


def _classify_bridge_connection_error(error: BaseException) -> str:
    """Phân loại theo safe code trước, rồi mới dùng classifier dùng chung."""
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        failure_code = getattr(current, "failure_code", None)
        if isinstance(failure_code, str):
            classified = _FAILURE_CLASS_BY_CODE.get(failure_code)
            if classified in _TERMINAL_CONNECTION_ERRORS:
                return classified
            if (
                getattr(current, "permanent", False) is True
                or getattr(current, "retryable", None) is False
            ):
                return "unknown"
            if classified is not None:
                return classified
        explicit_cause = getattr(current, "cause", None)
        current = (
            current.__cause__
            or (explicit_cause if isinstance(explicit_cause, BaseException) else None)
            or current.__context__
        )
    return classify_connection_error(error)


class BridgeStartupError(BridgeError):
    """Một phase startup thất bại; exception gốc nằm trong ``__cause__``."""

    def __init__(self, phase: str, cause: BaseException) -> None:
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
    "_SAFE_BRIDGE_FAILURE_CODES",
    "_TERMINAL_CONNECTION_ERRORS",
    "_classify_bridge_connection_error",
]
