"""Khởi động bridge và phân biệt thử lại một bước với thay cả tiến trình."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from _messaging._bridge_errors import (
    BridgeError,
    BridgeStartupError,
    _BridgeConnectionError,
    _classify_bridge_connection_error,
)
from _messaging._reconnect import ReconnectPolicy

_T = TypeVar("_T")


class _StartupClient(Protocol):
    """Những thao tác khởi động cần đến, độc lập với pipe và watchdog."""

    NEW_CLIENT_TIMEOUT: float
    REGULAR_CONNECT_TIMEOUT: float
    REGULAR_READY_TIMEOUT: float
    E2EE_CONNECT_TIMEOUT: float
    E2EE_READY_TIMEOUT: float
    _stop_event: threading.Event
    _terminal_reason: str | None
    _memory_only_e2ee: bool
    _new_client_started: bool
    _client_initialized: bool

    def _validate_contract(self) -> dict[str, Any]: ...  # Kiểm tra giao thức bridge.
    def _generation_requires_replacement(self) -> bool: ...  # Xét việc thay tiến trình.
    def _replace_generation(self) -> None: ...  # Khởi chạy tiến trình thay thế.
    def _wait_for_connection(
        self, *, require_e2ee: bool, timeout: float
    ) -> None: ...  # Chờ các kênh đã chọn sẵn sàng.
    def call_blocking(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0
    ) -> dict[str, Any]: ...  # Gửi RPC có thời hạn và chờ phản hồi.


def _run_phase(phase: str, action: Callable[[], _T]) -> _T:  # Gắn tên bước vào lỗi.
    try:
        return action()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        raise BridgeStartupError(phase, exc) from exc


@dataclass(slots=True, repr=False)
class _BridgeStartup:
    client: _StartupClient
    policy: ReconnectPolicy | None
    on_retry: Callable[[str, int, float], None] | None

    def _wait_for_retry(
        self, exc: BridgeStartupError, attempt: int
    ) -> bool:  # Chờ thử lại lỗi mạng nếu chính sách cho phép.
        if (
            self.policy is None
            or _classify_bridge_connection_error(exc) != "network"
            or not self.policy.allows(attempt)
        ):
            return False
        delay = self.policy.delay(attempt)
        if self.on_retry is not None:
            self.on_retry("network", attempt, delay)
        if self.client._stop_event.wait(delay):
            raise BridgeError("bridge process is closing") from exc
        return True

    def _retry_phase(
        self, phase: str, action: Callable[[], _T]
    ) -> _T:  # Thử lại một bước trên cùng tiến trình bridge.
        attempt = 0
        while True:
            try:
                return _run_phase(phase, action)
            except BridgeStartupError as exc:
                if (
                    self.client._terminal_reason
                    or self.client._generation_requires_replacement()
                ):
                    raise
                attempt += 1
                if not self._wait_for_retry(exc, attempt):
                    raise

    def connect(
        self, config: dict[str, Any], *, enable_e2ee: bool
    ) -> dict[str, Any]:  # Kết nối và thay tiến trình lỗi nếu được phép.
        client = self.client
        replacements = 0
        while True:
            try:
                return self._connect_generation(config, enable_e2ee=enable_e2ee)
            except BridgeStartupError as exc:
                if (
                    client._terminal_reason
                    or not client._generation_requires_replacement()
                ):
                    raise
                if client._memory_only_e2ee and client._new_client_started:
                    loss = _BridgeConnectionError(
                        "device_state_lost", retryable=False, permanent=True
                    )
                    raise BridgeStartupError(exc.phase, loss) from loss
                replacements += 1
                if not self._wait_for_retry(exc, replacements):
                    raise
            # Chạy ngoài except để lỗi tạo tiến trình mới không kế thừa
            # lỗi mạng cũ qua __context__ rồi bị thử lại nhầm.
            client._replace_generation()

    def _connect_generation(
        self, config: dict[str, Any], *, enable_e2ee: bool
    ) -> dict[str, Any]:  # Tạo client một lần rồi kết nối từng kênh.
        client = self.client
        contract = self._retry_phase("contract", client._validate_contract)
        if config.get("proxy") and "accountProxy" not in contract["capabilities"]:
            raise BridgeError("Bridge chưa hỗ trợ proxy theo tài khoản.")

        client._memory_only_e2ee = enable_e2ee and config.get("e2eeMemoryOnly") is True
        client._new_client_started = True
        # Mỗi tiến trình chỉ nhận newClient một lần, kể cả khi kết nối phải thử lại.
        _run_phase(
            "new client",
            lambda: client.call_blocking(
                "newClient", config, timeout=client.NEW_CLIENT_TIMEOUT
            ),
        )
        client._client_initialized = True
        info = self._retry_phase(
            "regular connect",
            lambda: client.call_blocking(
                "connect", timeout=client.REGULAR_CONNECT_TIMEOUT
            ),
        )
        self._retry_phase(
            "regular ready",
            lambda: client._wait_for_connection(
                require_e2ee=False, timeout=client.REGULAR_READY_TIMEOUT
            ),
        )
        if enable_e2ee:
            self._retry_phase(
                "E2EE connect",
                lambda: client.call_blocking(
                    "connectE2EE", timeout=client.E2EE_CONNECT_TIMEOUT
                ),
            )
            self._retry_phase(
                "E2EE ready",
                lambda: client._wait_for_connection(
                    require_e2ee=True, timeout=client.E2EE_READY_TIMEOUT
                ),
            )
        return info
