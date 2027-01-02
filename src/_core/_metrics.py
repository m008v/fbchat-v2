"""Structured bot metrics with bounded storage and no message payloads."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)
RPC_BUCKETS = (0.005, 0.025, 0.1, 0.5, 1.0, 5.0, 30.0, 120.0)
_STATES = frozenset(
    {
        "starting",
        "connected",
        "reconnecting",
        "auth_required",
        "fatal",
        "stopped",
        "standby",
        "lease_lost",
    }
)


@dataclass(frozen=True)
class MetricUpdate:
    name: str
    value: int | float


@dataclass(frozen=True)
class MetricsSnapshot:
    connection_state: str
    messages_sent: int
    messages_received: int
    reconnects: int
    dropped_events: int
    rpc_count: int
    rpc_seconds: float
    rpc_buckets: tuple[int, ...]
    webhook_forwarded: int = 0
    webhook_retries: int = 0
    webhook_failures: int = 0


class BotMetrics:
    def __init__(
        self, *, hook: Callable[[MetricUpdate], None] | None = None
    ) -> None:  # Khởi tạo bộ đếm và ngưỡng độ trễ RPC.
        self._hook = hook
        self._lock = threading.Lock()
        self._state = ("stopped", 0)
        self._sent = 0
        self._received = 0
        self._reconnects = 0
        self._dropped = 0
        self._rpc_count = 0
        self._rpc_seconds = 0.0
        self._rpc_buckets = [0] * len(RPC_BUCKETS)
        self._webhook_forwarded_count = 0
        self._webhook_retries_count = 0
        self._webhook_failures_count = 0

    def snapshot(self) -> MetricsSnapshot:  # Lấy số liệu tại cùng một thời điểm.
        with self._lock:
            return MetricsSnapshot(
                self._state[0],
                self._sent,
                self._received,
                self._reconnects,
                self._dropped,
                self._rpc_count,
                self._rpc_seconds,
                tuple(self._rpc_buckets),
                self._webhook_forwarded_count,
                self._webhook_retries_count,
                self._webhook_failures_count,
            )

    def _emit(self, name: str, value: int | float) -> None:  # Báo chỉ số mới qua hook.
        if self._hook is not None:
            try:
                self._hook(MetricUpdate(name, value))
            except Exception:
                _LOGGER.warning("Bot metric hook failed")

    def _sent_message(self) -> None:  # Đếm tin nhắn đã gửi.
        with self._lock:
            self._sent += 1
        self._emit("fbchat.messages.sent", 1)

    def _received_message(self) -> None:  # Đếm tin nhắn đã nhận.
        with self._lock:
            self._received += 1
        self._emit("fbchat.messages.received", 1)

    def _dropped_event(self) -> None:  # Đếm sự kiện bị bỏ qua.
        with self._lock:
            self._dropped += 1
        self._emit("fbchat.events.dropped", 1)

    def _webhook_forwarded(self) -> None:  # Đếm lượt chuyển tiếp qua webhook.
        with self._lock:
            self._webhook_forwarded_count += 1
        self._emit("fbchat.webhook.forwarded", 1)

    def _webhook_retried(self) -> None:  # Đếm lượt gửi lại webhook.
        with self._lock:
            self._webhook_retries_count += 1
        self._emit("fbchat.webhook.retries", 1)

    def _webhook_failed(self) -> None:  # Đếm lượt gửi webhook thất bại.
        with self._lock:
            self._webhook_failures_count += 1
        self._emit("fbchat.webhook.failures", 1)

    def _rpc_finished(self, seconds: float) -> None:  # Ghi độ trễ RPC theo ngưỡng.
        with self._lock:
            self._rpc_count += 1
            self._rpc_seconds += seconds
            for index, upper_bound in enumerate(RPC_BUCKETS):
                if seconds <= upper_bound:
                    self._rpc_buckets[index] += 1
        self._emit("fbchat.bridge.rpc.duration", seconds)

    def _connection_changed(
        self, state: str, attempt: int = 0
    ) -> None:  # Cập nhật trạng thái và đếm lần kết nối lại.
        if state not in _STATES:
            raise ValueError("Trạng thái kết nối không hợp lệ.")
        with self._lock:
            if self._state == (state, attempt):
                return
            self._state = (state, attempt)
            if state == "reconnecting":
                self._reconnects += 1
        if state == "reconnecting":
            self._emit("fbchat.reconnects", 1)


def prometheus_metrics(
    metrics: Mapping[str, BotMetrics],
) -> str:  # Xuất số liệu Prometheus theo tên tài khoản.
    """Render Prometheus text format using operator-defined account aliases."""
    snapshots = {
        alias.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n"): data.snapshot()
        for alias, data in metrics.items()
    }
    families = (
        ("fbchat_messages_sent_total", "messages_sent"),
        ("fbchat_messages_received_total", "messages_received"),
        ("fbchat_reconnects_total", "reconnects"),
        ("fbchat_dropped_events_total", "dropped_events"),
        ("fbchat_webhook_forwarded_total", "webhook_forwarded"),
        ("fbchat_webhook_retries_total", "webhook_retries"),
        ("fbchat_webhook_failures_total", "webhook_failures"),
    )
    lines: list[str] = []
    for name, attribute in families:
        lines.append(f"# TYPE {name} counter")
        for alias, snapshot in snapshots.items():
            lines.append(f'{name}{{account="{alias}"}} {getattr(snapshot, attribute)}')
    lines.append("# TYPE fbchat_connection_state gauge")
    for alias, snapshot in snapshots.items():
        lines.append(
            f'fbchat_connection_state{{account="{alias}",state="{snapshot.connection_state}"}} 1'
        )
    histogram = "fbchat_bridge_rpc_duration_seconds"
    lines.append(f"# TYPE {histogram} histogram")
    for alias, snapshot in snapshots.items():
        labels = f'account="{alias}"'
        for bound, count in zip(RPC_BUCKETS, snapshot.rpc_buckets):
            lines.append(f'{histogram}_bucket{{{labels},le="{bound:g}"}} {count}')
        lines.append(f'{histogram}_bucket{{{labels},le="+Inf"}} {snapshot.rpc_count}')
        lines.append(f"{histogram}_sum{{{labels}}} {snapshot.rpc_seconds}")
        lines.append(f"{histogram}_count{{{labels}}} {snapshot.rpc_count}")
    return "\n".join(lines) + "\n"
