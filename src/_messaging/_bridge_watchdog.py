"""Kiểm tra sức khỏe định kỳ và tự khởi động lại generation của Go bridge."""

from __future__ import annotations

import datetime
import threading
import time
from dataclasses import dataclass
from typing import Any

from _core._console import safe_print as _safe_print
from _messaging._bridge_errors import (
    BridgeError,
    _BRIDGE_STATE_EVENT,
    _bridge_failure_reason,
    _classify_bridge_connection_error,
    _safe_failure_code,
    _safe_fatal_reason,
)
from _messaging._bridge_process import _BridgeRPCProcess
from _messaging._bridge_redaction import _format_exception_chain


@dataclass(frozen=True, slots=True)
class _BridgeHealth:
    healthy: bool
    connected: bool = False
    e2ee_connected: bool = False
    native_reconnecting: bool = False
    failure_code: str = ""
    retryable: bool | None = None
    permanent: bool = False


class _BridgeProcess(_BridgeRPCProcess):
    """Mở rộng `_BridgeRPCProcess` với health probe và watchdog auto-respawn."""

    _watchdog_thread: threading.Thread | None

    def _probe_health(self) -> _BridgeHealth | None:  # Kiểm tra bridge khi rảnh.
        _, generation = self._snapshot_process()
        with self._rpc_condition:
            if self._timed_out_generation == generation:
                raise BridgeError("a bridge RPC timed out")
            if self._active_rpc_calls > 0 or self._recovery_owner is not None:
                return None
            self._health_probe_active = True
        try:
            self._validate_contract(health_probe=True)
            if not self._connect_cfg:
                return _BridgeHealth(healthy=True)
            status = self._call_blocking_impl(
                "isConnected",
                None,
                self.HEALTH_RPC_TIMEOUT,
            )
            healthy = status.get("connected") is True and (
                not self._enable_e2ee or status.get("e2eeConnected") is True
            )
            raw_failure_code = status.get("failureCode")
            if self._account_transport is not None and raw_failure_code in (
                "auth_failed",
                "checkpoint_required",
            ):
                self._account_transport._require_auth()
            retryable_value = status.get("retryable")
            return _BridgeHealth(
                healthy=healthy,
                connected=status.get("connected") is True,
                e2ee_connected=status.get("e2eeConnected") is True,
                native_reconnecting=status.get("nativeReconnecting") is True,
                failure_code=_safe_failure_code(raw_failure_code),
                retryable=(
                    retryable_value if isinstance(retryable_value, bool) else None
                ),
                permanent=status.get("permanent") is True,
            )
        finally:
            with self._rpc_condition:
                self._health_probe_active = False
                self._rpc_condition.notify_all()

    def start_watchdog(
        self, connect_cfg: dict[str, Any] | None = None, enable_e2ee: bool = True
    ) -> threading.Thread:  # Khởi chạy hoặc dùng lại luồng giám sát.
        """Khởi động watchdog thread giám sát subprocess.

        Khi bridge crash, treo RPC hoặc mất kết nối quá lâu, watchdog sẽ:
        1. Dừng generation lỗi và đợi theo reconnect policy.
        2. Respawn subprocess rồi xác thực protocol/version.
        3. Replay `newClient` + `connect` + `connectE2EE` theo cấu hình.
        4. Chỉ reset retry sau khi generation mới chạy ổn định.
        5. Emit `bridge_fatal` khi policy dừng retry hoặc gặp lỗi permanent.

        Direct `_BridgeProcess` callers không truyền policy vẫn dùng giới hạn
        legacy `MAX_RETRIES`; public listener luôn truyền `ReconnectPolicy`.
        """
        with self._state_lock:
            self._connect_cfg = dict(connect_cfg or {})
            if isinstance(self._connect_cfg.get("cookies"), dict):
                self._connect_cfg["cookies"] = dict(self._connect_cfg["cookies"])
            self._enable_e2ee = enable_e2ee
            existing = self._watchdog_thread
            if existing is not None and existing.is_alive():
                return existing
            if self._closed or self._stop_event.is_set():
                raise BridgeError("cannot start watchdog after bridge close")
            thread = threading.Thread(
                target=self._run_watchdog,
                daemon=True,
                name="bridge-watchdog",
            )
            self._watchdog_thread = thread
            thread.start()
            return thread

    def _run_watchdog(self) -> None:  # Báo lỗi nếu luồng giám sát dừng bất thường.
        try:
            self._watchdog_loop()
        finally:
            if not self._stop_event.is_set() and self._terminal_reason is None:
                self._emit_bridge_fatal(reason="unknown", retries=0)

    def _watchdog_loop(self) -> None:  # Theo dõi kết nối và phục hồi theo chính sách.
        failures = 0
        healthy_since = time.monotonic()
        unhealthy_checks = 0
        native_reconnecting = False
        native_retry_deadline = 0.0
        while not self._stop_event.is_set():
            if (
                self._stop_event.wait(self.HEALTH_INTERVAL)
                or self._terminal_reason is not None
            ):
                return
            try:
                proc, _ = self._snapshot_process()
                if proc.poll() is not None:
                    raise BridgeError("bridge process exited")
                with self._event_queue_lock:
                    revision = self._connection_revision
                health = self._probe_health()
                if health is None:
                    continue
                # Reader có thể đã nhận trạng thái mới sau phản hồi isConnected.
                # Kiểm tra lại cả lúc xếp hàng để tránh race sau bước này.
                with self._event_queue_lock:
                    if revision != self._connection_revision:
                        continue
                reason = _bridge_failure_reason(
                    health.failure_code,
                    permanent=health.permanent,
                    retryable=health.retryable,
                )
                if reason is not None and reason != "network":
                    self._enqueue_event(
                        {
                            "type": _BRIDGE_STATE_EVENT,
                            "data": {
                                "connected": False,
                                "e2eeConnected": False,
                                "reason": reason,
                            },
                        }
                    )
                    self._emit_bridge_fatal(reason=reason, retries=failures)
                    return
                if health.healthy:
                    unhealthy_checks = 0
                    # Kết nối có thể ngắt và phục hồi giữa hai lần probe.
                    # Probe chỉ kiểm tra binary (không có client) không có cờ này.
                    if health.connected:
                        self._enqueue_probe_state(health, revision)
                    if native_reconnecting:
                        native_reconnecting = False
                        native_retry_deadline = 0.0
                        healthy_since = time.monotonic()
                    stable_reset_after = (
                        self._reconnect_policy.stable_reset_after
                        if self._reconnect_policy is not None
                        else self.STABLE_UPTIME
                    )
                    if time.monotonic() - healthy_since >= stable_reset_after:
                        failures = 0
                    continue
                if health.native_reconnecting:
                    unhealthy_checks = 0
                    now = time.monotonic()
                    if not native_reconnecting or now >= native_retry_deadline:
                        attempt = failures + 1
                        if not self._recovery_retry_allowed(attempt):
                            reason = (
                                "retry_disabled"
                                if self._reconnect_policy is not None
                                and not self._reconnect_policy.enabled
                                else "retry_exhausted"
                            )
                            self._emit_bridge_fatal(reason=reason, retries=failures)
                            return
                        failures = attempt
                        delay = self._recovery_retry_delay(attempt)
                        native_retry_deadline = now + delay
                    self._enqueue_probe_state(
                        health,
                        revision,
                        attempt=failures,
                        next_retry_in=native_retry_deadline - now,
                    )
                    native_reconnecting = True
                    continue
                native_reconnecting = False
                native_retry_deadline = 0.0
                unhealthy_checks += 1
                if unhealthy_checks < self.UNHEALTHY_CHECK_LIMIT:
                    self._enqueue_probe_state(health, revision)
                    continue
                raise BridgeError("bridge connection remained unhealthy")
            except BridgeError as exc:
                unhealthy_checks = 0
                reason = _classify_bridge_connection_error(exc)
                if reason != "network":
                    self._emit_bridge_fatal(reason=reason, retries=failures)
                    return

            if self._terminal_reason is not None:
                return
            recovered, failures = self._recover_process(failures)
            if not recovered:
                return
            healthy_since = time.monotonic()

    def _enqueue_probe_state(
        self,
        health: _BridgeHealth,
        revision: int,
        *,
        attempt: int = 0,
        next_retry_in: float = 0.0,
    ) -> None:  # Xếp kết quả kiểm tra còn hiệu lực vào hàng đợi.
        state: dict[str, Any] = {
            "connected": health.connected,
            "e2eeConnected": health.e2ee_connected,
        }
        if not health.healthy:
            state["reason"] = "network"
        if health.native_reconnecting:
            state.update(
                nativeReconnecting=True,
                attempt=attempt,
                nextRetryIn=next_retry_in,
            )
        self._enqueue_event(
            {"type": _BRIDGE_STATE_EVENT, "data": state}, probe_revision=revision
        )

    def _emit_bridge_fatal(
        self, *, reason: str, retries: int
    ) -> None:  # Báo lý do dừng bridge và số lần đã thử lại.
        safe_reason = _safe_fatal_reason(reason)
        self._enqueue_event(
            {
                "type": "bridge_fatal",
                "error": safe_reason,
                "reason": safe_reason,
                "retries": retries,
            }
        )

    def _recovery_retry_allowed(self, attempt: int) -> bool:  # Kiểm tra số lần thử lại.
        if self._reconnect_policy is not None:
            return self._reconnect_policy.allows(attempt)
        return attempt <= self.MAX_RETRIES

    def _recovery_retry_delay(self, attempt: int) -> float:  # Tính độ trễ phục hồi.
        if self._reconnect_policy is not None:
            return self._reconnect_policy.delay(attempt)
        return self.BASE_BACKOFF * (2 ** (attempt - 1))

    def _enqueue_recovery_retry(
        self, reason: str, attempt: int, delay: float
    ) -> None:  # Báo lần thử lại tiếp theo và thời gian chờ.
        self._enqueue_event(
            {
                "type": _BRIDGE_STATE_EVENT,
                "data": {
                    "connected": False,
                    "e2eeConnected": False,
                    "generationRecovering": True,
                    "reason": reason,
                    "attempt": attempt,
                    "nextRetryIn": delay,
                },
            }
        )

    def _retire_current_generation(self) -> None:  # Chặn RPC mới rồi dừng tiến trình.
        with self._state_lock:
            if self._closed or self._stop_event.is_set():
                return
            # Even a child that has already exited still has parent-side pipes.
            proc, generation = self._proc, self._generation
        # Keep RPCs blocked after the transaction even if termination fails.
        self._taint_generation(proc, generation)
        self._terminate_process(proc)

    def _recover_process(
        self, failures: int
    ) -> tuple[bool, int]:  # Thay tiến trình và kết nối lại theo cấu hình cũ.
        """Replace and replay a generation while external RPC calls are gated."""
        try:
            self._begin_recovery_transaction()
        except BridgeError:
            return False, failures
        try:
            self._retire_current_generation()
            self._enqueue_event(
                {
                    "type": _BRIDGE_STATE_EVENT,
                    "data": {
                        "connected": False,
                        "e2eeConnected": False,
                        "generationRecovering": True,
                    },
                }
            )

            if self._memory_only_e2ee and self._client_initialized:
                self._emit_bridge_fatal(reason="device_state_lost", retries=failures)
                return False, failures

            while not self._stop_event.is_set() and self._terminal_reason is None:
                failures += 1
                if not self._recovery_retry_allowed(failures):
                    reason = (
                        "retry_disabled"
                        if self._reconnect_policy is not None
                        and not self._reconnect_policy.enabled
                        else "retry_exhausted"
                    )
                    _safe_print(
                        f"[{datetime.datetime.now()}] Bridge reconnect stopped "
                        f"({reason})."
                    )
                    self._emit_bridge_fatal(reason=reason, retries=failures - 1)
                    return False, failures

                backoff = self._recovery_retry_delay(failures)
                self._enqueue_recovery_retry("network", failures, backoff)
                _safe_print(
                    f"[{datetime.datetime.now()}] Bridge unavailable. "
                    f"Respawning in {backoff:.1f}s (attempt {failures})"
                )
                if self._stop_event.wait(backoff) or self._terminal_reason is not None:
                    return False, failures

                try:
                    self._spawn()
                    if self._connect_cfg:
                        self.connect_client(
                            self._connect_cfg,
                            enable_e2ee=self._enable_e2ee,
                            on_retry=self._enqueue_recovery_retry,
                        )
                    else:
                        self._validate_contract()
                    # connect_client can replace a timed-out process during
                    # startup. Publish or retire the generation it left behind.
                    proc, generation = self._snapshot_process()
                    self._enqueue_event(
                        {
                            "type": _BRIDGE_STATE_EVENT,
                            "data": {
                                "connected": bool(self._connect_cfg),
                                "e2eeConnected": bool(
                                    self._connect_cfg and self._enable_e2ee
                                ),
                                "generationRecovering": False,
                                "generation": generation,
                            },
                        },
                        origin=(proc, generation),
                        require_live=True,
                    )
                    self._enqueue_event(
                        {
                            "type": "potential_message_gap",
                            "data": {
                                "reason": "bridge_respawn",
                                "generation": generation,
                            },
                        }
                    )
                    _safe_print(
                        f"[{datetime.datetime.now()}] Respawn successful "
                        f"(attempt {failures})"
                    )
                    return True, failures
                except Exception as exc:  # noqa: BLE001
                    self._retire_current_generation()
                    detail = (
                        _format_exception_chain(exc)
                        if self._log_stderr
                        else type(exc).__name__
                    )
                    _safe_print(f"[{datetime.datetime.now()}] Respawn failed: {detail}")
                    reason = _classify_bridge_connection_error(exc)
                    if reason != "network":
                        self._emit_bridge_fatal(reason=reason, retries=failures)
                        return False, failures
            return False, failures
        finally:
            self._end_recovery_transaction()


__all__ = [
    "_BridgeHealth",
    "_BridgeProcess",
]
