"""Hàng đợi hữu hạn cho sự kiện từ reader và watchdog của bridge."""

from __future__ import annotations

import queue
import sys
from typing import Any

from _messaging._bridge_errors import _BRIDGE_STATE_EVENT

_UNCHANGED = object()


def _ready_flag(value: object) -> bool | None:  # Giữ cờ cũ khi nhận giá trị nội bộ.
    """Chỉ sentinel nội bộ được giữ cờ cũ. Dữ liệu sai kiểu luôn tắt cờ."""
    return None if value is _UNCHANGED else value is True


def _recovery_marker(event: dict[str, Any]) -> bool | None:  # Đọc cờ phục hồi nội bộ.
    if event.get("type") == _BRIDGE_STATE_EVENT:
        marker = (event.get("data") or {}).get("generationRecovering")
        if type(marker) is bool:
            return marker
    return None


class _BridgeEventQueue(queue.Queue[dict[str, Any]]):
    def __init__(self, maxsize: int) -> None:  # Khởi tạo hàng đợi và bộ đệm trạng thái.
        super().__init__(maxsize)
        self._pending_state: dict[str, Any] | None = None

    def put_latest(self, event: dict[str, Any]) -> bool:  # Bỏ sự kiện cũ nhất khi đầy.
        """Trả về True chỉ khi thực sự loại một event khỏi queue."""
        try:
            self.put_nowait(event)
            return False
        except queue.Full:
            # Listener có thể đã lấy một event sau lần thử đầu tiên.
            with self.not_full:
                if sys.version_info >= (3, 13) and self.is_shutdown:
                    raise queue.ShutDown
                dropped = self.maxsize > 0 and self._qsize() >= self.maxsize
                if dropped:
                    self._remember_state(self._get())
                else:
                    # Khi thay thế, event mới kế thừa lượt task của event bị loại.
                    self.unfinished_tasks += 1
                self._put(event)
                self.not_empty.notify()
                return dropped

    def _remember_state(
        self, event: dict[str, Any]
    ) -> None:  # Gộp trạng thái từ các sự kiện bị loại.
        """Gộp trạng thái của phần đầu FIFO đã mất, dưới mutex của Queue."""
        kind = event.get("type")
        data = event.get("data") or {}
        pending = self._pending_state
        if kind == "closed":
            self._pending_state = {"generationRecovering": True}
        elif _recovery_marker(event) is not None:
            self._pending_state = dict(data)
        elif pending is not None and pending.get("generationRecovering") is True:
            # Chỉ handshake mới được kết thúc quá trình phục hồi.
            return
        elif kind == _BRIDGE_STATE_EVENT:
            self._pending_state = dict(data)
            if pending is not None and pending.get("generationRecovering") is False:
                self._pending_state["generationRecovering"] = False
        elif kind in {"ready", "reconnected", "e2eeConnected", "disconnected"}:
            # Lần tràn sau có thể chỉ ảnh hưởng một kênh.
            if pending is None:
                pending = {"connected": _UNCHANGED, "e2eeConnected": _UNCHANGED}
            encrypted = kind == "e2eeConnected" or (
                kind == "disconnected" and data.get("isE2EE") is True
            )
            pending["e2eeConnected" if encrypted else "connected"] = (
                kind != "disconnected"
            )
            self._pending_state = pending

    def get_for_listener(
        self, timeout: float
    ) -> dict[str, Any]:  # Trả trạng thái đã gộp trước sự kiện mới.
        """Áp dụng trạng thái bị loại trước các event còn lại, đúng thứ tự FIFO."""
        with self.not_empty:
            if not self.not_empty.wait_for(
                lambda: (
                    self._pending_state is not None
                    or self._qsize() > 0
                    or (sys.version_info >= (3, 13) and self.is_shutdown)
                ),
                timeout,
            ):
                raise queue.Empty
            if sys.version_info >= (3, 13) and self.is_shutdown and not self._qsize():
                raise queue.ShutDown
            if self._pending_state is not None:
                state, self._pending_state = self._pending_state, None
                return {"type": _BRIDGE_STATE_EVENT, "data": state}
            event = self._get()
            self.not_full.notify()
            return event
