"""Shared retry policy and payload-free connection status for listeners."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import ssl
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any

import httpx
from paho.mqtt.client import WebsocketConnectionError

ConnectionCallback = Callable[[dict[str, Any]], None]
_STATES = frozenset(
    {"starting", "connected", "reconnecting", "auth_required", "fatal", "stopped"}
)
_TERMINAL_STATES = frozenset({"auth_required", "fatal", "stopped"})
_REASONS = frozenset(
    {
        "",
        "network",
        "auth_required",
        "configuration",
        "protocol",
        "unknown",
        "retry_exhausted",
        "retry_disabled",
        "device_state_lost",
        "message_gap_possible",
        "cancelled",
        "stopped",
    }
)


def run_listener_worker(
    action: Callable[[], None],
) -> asyncio.Future[None]:  # Chạy tác vụ listener trên luồng riêng.
    """Run a listener or its stop hook independently of the default RPC pool."""
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fbchat-listener")
    try:
        worker = loop.run_in_executor(executor, copy_context().run, action)
    except BaseException:
        executor.shutdown(wait=False)
        raise
    # The blocking action has already returned when the callback runs. Never
    # join a still-running action if its asyncio wrapper was cancelled.
    worker.add_done_callback(lambda done: executor.shutdown(wait=not done.cancelled()))
    return worker


async def finish_listener_worker(
    worker: asyncio.Future[None], stop: Callable[[], None] | None
) -> None:  # Chờ dọn dẹp xong dù bị hủy nhiều lần.
    """Finish cancellation cleanup even if the caller is cancelled repeatedly."""

    async def cleanup() -> None:  # Yêu cầu dừng rồi chờ worker kết thúc.
        if stop is not None:
            try:
                await run_listener_worker(stop)
            except Exception:
                logging.getLogger(__name__).warning(
                    "Listener stop failed during cleanup"
                )
        # Cancellation wins over a simultaneous transport failure, but the
        # worker still has to finish before the caller releases ownership.
        await asyncio.gather(worker, return_exceptions=True)

    cleanup_task = asyncio.create_task(cleanup())
    while True:
        try:
            await asyncio.shield(cleanup_task)
            return
        except asyncio.CancelledError:
            if cleanup_task.cancelled():
                raise


@dataclass(frozen=True)
class ReconnectPolicy:
    """Retry transient connection failures; attempts count retries, not startup."""

    enabled: bool = True
    initial_delay: float = 1.0
    max_delay: float = 60.0
    multiplier: float = 2.0
    jitter: float = 0.2
    max_attempts: int | None = None
    stable_reset_after: float = 60.0

    def __post_init__(self) -> None:  # Kiểm tra các giới hạn kết nối lại.
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled must be a bool")
        for name in (
            "initial_delay",
            "max_delay",
            "multiplier",
            "jitter",
            "stable_reset_after",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if self.initial_delay <= 0 or self.max_delay < self.initial_delay:
            raise ValueError("delays must be positive and max_delay >= initial_delay")
        if self.multiplier < 1 or not 0 <= self.jitter < 1:
            raise ValueError("multiplier must be >= 1 and jitter must be in [0, 1)")
        if self.stable_reset_after <= 0:
            raise ValueError("stable_reset_after must be positive")
        if self.max_attempts is not None and (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 0
        ):
            raise ValueError("max_attempts must be a non-negative int or None")

    @staticmethod
    def _validate_attempt(attempt: int) -> None:  # Kiểm tra số lần thử bắt đầu từ 1.
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("attempt must be a positive int")

    def allows(self, attempt: int) -> bool:  # Kiểm tra còn được phép thử lại hay không.
        self._validate_attempt(attempt)
        return self.enabled and (
            self.max_attempts is None or attempt <= self.max_attempts
        )

    def delay(self, attempt: int) -> float:  # Tính độ trễ thử lại có jitter.
        self._validate_attempt(attempt)
        if self.multiplier == 1 or self.initial_delay == self.max_delay:
            base = self.initial_delay
        else:
            # Clamp the exponent before evaluation, including multi-day outages.
            ceiling = math.ceil(
                (math.log(self.max_delay) - math.log(self.initial_delay))
                / math.log(self.multiplier)
            )
            base = (
                self.max_delay
                if attempt - 1 >= ceiling
                else min(
                    self.max_delay,
                    math.exp(
                        math.log(self.initial_delay)
                        + (attempt - 1) * math.log(self.multiplier)
                    ),
                )
            )
        return min(
            self.max_delay, base * random.uniform(1 - self.jitter, 1 + self.jitter)
        )


class ConnectionFailure(RuntimeError):
    """A safe, machine-readable connection failure without provider payloads."""

    def __init__(self, reason: str) -> None:  # Chỉ cho phép thử lại với lỗi mạng.
        self.reason = reason if reason in _REASONS else "unknown"
        self.failure_code = self.reason
        self.retryable = self.reason == "network"
        super().__init__(f"Connection failed ({self.reason})")


class ConnectionStateTracker:
    """Thread-safe snapshots; callbacks never receive exceptions or credentials."""

    def __init__(
        self, callback: ConnectionCallback | None = None
    ) -> None:  # Khởi tạo trạng thái đã dừng và callback.
        if callback is not None and not callable(callback):
            raise TypeError("connection callback must be callable or None")
        self._lock = threading.Lock()
        self._callback = callback
        self._status: dict[str, Any] = {
            "state": "stopped",
            "reason": "",
            "attempt": 0,
            "next_retry_in": 0.0,
        }

    def snapshot(self) -> dict[str, Any]:  # Sao chép trạng thái dưới khóa.
        with self._lock:
            return dict(self._status)

    def set_callback(
        self, callback: ConnectionCallback | None
    ) -> None:  # Thay callback nhận trạng thái kết nối.
        if callback is not None and not callable(callback):
            raise TypeError("connection callback must be callable or None")
        with self._lock:
            self._callback = callback

    def update(
        self,
        state: str,
        reason: str = "",
        attempt: int = 0,
        next_retry_in: float = 0.0,
    ) -> None:  # Báo thay đổi trạng thái sau khi nhả khóa.
        if not isinstance(state, str) or state not in _STATES:
            raise ValueError("invalid connection state")
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
            raise ValueError("attempt must be a non-negative int")
        if (
            isinstance(next_retry_in, bool)
            or not isinstance(next_retry_in, (int, float))
            or not math.isfinite(next_retry_in)
            or next_retry_in < 0
        ):
            raise ValueError("next_retry_in must be finite and non-negative")
        status = {
            "state": state,
            "reason": (
                reason if isinstance(reason, str) and reason in _REASONS else "unknown"
            ),
            "attempt": attempt,
            "next_retry_in": float(next_retry_in),
        }
        with self._lock:
            if self._status["state"] in _TERMINAL_STATES and state not in {
                "starting",
                "stopped",
            }:
                return
            if status == self._status:
                return
            self._status = status
            callback = self._callback
        if callback is not None:
            try:
                callback(dict(status))
            except Exception:
                # Callback failures must not kill the transport or leak payloads.
                logging.getLogger(__name__).warning("Connection state callback failed")


def classify_connection_error(error: BaseException) -> str:  # Phân loại lỗi kết nối.
    """Classify connection failures only; unknown failures are never retried."""
    current: BaseException | None = error
    seen: set[int] = set()
    fallback = "unknown"
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        for attribute in ("failure_code", "error_code", "reason"):
            code = getattr(current, attribute, None)
            if isinstance(code, str) and code in {
                "auth_required",
                "configuration",
                "protocol",
                "network",
            }:
                return str(code)
        if isinstance(current, ssl.SSLCertVerificationError):
            return "configuration"
        if isinstance(current, httpx.HTTPStatusError):
            status = current.response.status_code
            if status in {401, 403}:
                return "auth_required"
            if status in {408, 425, 429} or 500 <= status < 600:
                return "network"
            return "configuration"
        text = str(current).lower()
        if any(
            marker in text
            for marker in (
                "checkpoint",
                "unauthorized",
                "not authenticated",
                "not yet authenticated",
                "authentication failed",
                "invalid credentials",
                "login required",
                "session expired",
                "cookie expired",
                "invalid cookie",
                "logged out",
            )
        ):
            return "auth_required"
        if any(
            marker in text
            for marker in (
                "protocol",
                "capabilities",
                "binary version",
                "malformed bridge response",
            )
        ):
            return "protocol"
        if isinstance(current, WebsocketConnectionError):
            # Paho discards HTTP status on upgrade failure. A rejected cookie
            # must not become an unlimited generic OSError retry loop.
            return "unknown"
        if isinstance(
            current,
            (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError),
        ):
            return "configuration"
        if isinstance(
            current,
            (
                OSError,
                TimeoutError,
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.ProxyError,
                httpx.RemoteProtocolError,
            ),
        ):
            # HTTPX/socket wrappers can conceal a permanent TLS/config cause.
            # Inspect the chain before accepting a generic network fallback.
            fallback = "network"
        if any(
            marker in text
            for marker in (
                "timed out",
                "timeout",
                "network",
                "connection reset",
                "broken pipe",
                "socket disconnected",
                "process exited",
                "process is not running",
                "connection did not become ready",
                "connection remained unhealthy",
            )
        ):
            fallback = "network"
        cause = current.__cause__ or current.__context__
        if cause is None:
            if isinstance(current, (ValueError, TypeError)):
                return "configuration"
            break
        current = cause
    return fallback
