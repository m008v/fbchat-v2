"""Hàng đợi MQTT dùng chung cho người đọc đồng bộ và bất đồng bộ."""

from __future__ import annotations

import asyncio
import math
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

DEFAULT_MESSAGE_QUEUE_MAXSIZE = 1000


def _validate_receive_timeout(timeout: float | None) -> None:  # Kiểm tra hạn chờ tin.
    if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
        raise ValueError("'timeout' must be a finite, non-negative number")


class _MessageQueue(queue.Queue[dict[str, Any]]):
    """Keep arrival times in lockstep with blocking reads and overflow drops."""

    def __init__(
        self,
        maxsize: int,
        notify: Callable[[], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:  # Tạo hàng đợi ghi lại thời điểm tin đến.
        super().__init__(maxsize)
        self._arrivals: deque[float] = deque()
        self._notify = notify
        self._clock = clock

    def put(
        self, item: dict[str, Any], block: bool = True, timeout: float | None = None
    ) -> None:  # Báo cho bên đọc sau khi xếp tin.
        super().put(item, block=block, timeout=timeout)
        # Release the queue mutex before taking the listener's receive lock.
        self._notify()

    if sys.version_info >= (3, 13):

        def shutdown(self, immediate: bool = False) -> None:  # Báo dừng cho bên đọc.
            super().shutdown(immediate)
            self._notify()

    def put_latest(
        self, item: dict[str, Any]
    ) -> bool:  # Nhường chỗ cho tin mới khi đầy.
        """Insert an event and report whether it actually displaced another."""
        try:
            self.put_nowait(item)
            return False
        except queue.Full:
            # A reader may have made space since put_nowait() failed.
            with self.not_full:
                if sys.version_info >= (3, 13) and self.is_shutdown:
                    raise queue.ShutDown
                dropped = self.maxsize > 0 and self._qsize() >= self.maxsize
                if dropped:
                    self._get()
                else:
                    # A replacement inherits the discarded item's task slot.
                    self.unfinished_tasks += 1
                self._put(item)
                self.not_empty.notify()
            self._notify()
            return dropped

    # Queue calls both hooks under its mutex, including for get_nowait().
    def _put(self, item: dict[str, Any]) -> None:  # Lưu thời điểm tin vào hàng đợi.
        self._arrivals.append(self._clock())
        super()._put(item)

    def _get(self) -> dict[str, Any]:  # Lấy tin và bỏ mốc giờ tương ứng.
        self._arrivals.popleft()
        return super()._get()

    def get_if_ready(
        self, deadline: float | None, *, raise_on_shutdown: bool = False
    ) -> dict[str, Any] | None:  # Chỉ lấy tin đầu nếu đến đúng hạn.
        # A wake-up may belong to a message already taken by another reader.
        # Check the actual head and remove it under the same queue lock.
        with self.not_empty:
            if not self._arrivals:
                if (
                    sys.version_info >= (3, 13)
                    and raise_on_shutdown
                    and self.is_shutdown
                ):
                    raise queue.ShutDown
                return None
            if deadline is not None and self._arrivals[0] > deadline:
                return None
            item = self._get()
            self.not_full.notify()
            return item


class _MessageReceiver:
    """Giữ thứ tự tin và thời hạn chờ của mỗi lượt đọc trong cùng một phiên."""

    def __init__(
        self, message_queue_maxsize: int, *, clock: Callable[[], float]
    ) -> None:  # Tạo hàng đợi chung cho hai cách đọc tin.
        try:
            queue_size = int(message_queue_maxsize)
        except (TypeError, ValueError):
            queue_size = DEFAULT_MESSAGE_QUEUE_MAXSIZE
        if queue_size < 1:
            queue_size = DEFAULT_MESSAGE_QUEUE_MAXSIZE

        self.messageQueueMaxSize = queue_size
        self.messageQueue = _MessageQueue(
            queue_size, self._wake_message_waiters, clock=clock
        )
        # Khi phát tin, queue gọi lại _wake_message_waiters() ngay trên
        # luồng đang giữ khóa để kiểm tra phiên và cập nhật dữ liệu.
        self._receive_lock = threading.RLock()
        self._receive_ready = threading.Condition(self._receive_lock)
        self._receive_generation = 0
        self._receivers: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}
        self._clock = clock
        self._stop_event = threading.Event()
        self.droppedMessages = 0

    def get_message_blocking(
        self, block: bool = False, timeout: float | None = None
    ) -> dict[str, Any] | None:  # Đọc tin đồng bộ với tùy chọn chờ.
        """Chờ tối đa đến khi phiên hiện tại dừng, vẫn cho phép đọc tin có sẵn."""
        if block:
            _validate_receive_timeout(timeout)
        deadline = self._clock() + timeout if block and timeout is not None else None
        with self._receive_ready:
            generation = self._receive_generation
            while generation == self._receive_generation:
                body = self.messageQueue.get_if_ready(deadline, raise_on_shutdown=True)
                if body is not None or not block or self._stop_event.is_set():
                    return body
                remaining = None if deadline is None else deadline - self._clock()
                if remaining is not None and remaining <= 0:
                    return None
                self._receive_ready.wait(remaining)
        return None

    async def get_message(
        self, timeout: float | None = None
    ) -> dict[str, Any] | None:  # Chờ tin mà không chặn vòng lặp asyncio.
        """Chờ tin nhắn, trả None khi hết hạn hoặc đã ngắt kết nối và queue rỗng."""
        _validate_receive_timeout(timeout)
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else self._clock() + timeout
        generation: int | None = None
        while True:
            # Check and subscribe atomically with respect to notification.
            with self._receive_lock:
                if generation is not None and generation != self._receive_generation:
                    return None
                # A graceful shutdown can follow the last put while its
                # notification waits for this lock. Drain before returning None.
                shutdown = sys.version_info >= (3, 13) and self.messageQueue.is_shutdown
                body = self.messageQueue.get_if_ready(deadline)
                if body is not None or self._stop_event.is_set() or shutdown:
                    return body
                remaining = None if deadline is None else deadline - self._clock()
                if remaining is not None and remaining <= 0:
                    return None
                generation = self._receive_generation
                ready = asyncio.Event()
                self._receivers[ready] = loop

            timer = None
            try:
                if remaining is not None:
                    timer = loop.call_later(remaining, ready.set)
                await ready.wait()
            finally:
                if timer is not None:
                    timer.cancel()
                with self._receive_lock:
                    self._receivers.pop(ready, None)

    def _wake_message_waiters(self) -> None:  # Báo cho cả luồng và tác vụ đang chờ tin.
        with self._receive_ready:
            self._receive_ready.notify_all()
            if not self._receivers:
                return
            waiters, self._receivers = self._receivers, {}
        for ready, loop in waiters.items():
            try:
                loop.call_soon_threadsafe(ready.set)
            except RuntimeError:
                if not loop.is_closed():
                    raise
