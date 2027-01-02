"""Mã hóa lệnh JSON-RPC và ghép phản hồi với lệnh của đúng tiến trình bridge."""

from __future__ import annotations

import json
import threading
from queue import Queue
from typing import Any

from _messaging._bridge_errors import BridgeError


def _encode_request(
    request_id: int, method: str, params: dict[str, Any] | None, *, limit: int
) -> bytes:
    payload = {"id": request_id, "method": method, "params": params or {}}
    try:
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BridgeError(f"{method}: request is not JSON serializable") from exc
    if len(line) > limit:
        raise BridgeError(f"{method}: request exceeds the 150 MiB JSON-RPC limit")
    return line


class _PendingRPCs:
    """Mỗi yêu cầu có một người nhận, kể cả khi bridge trả lời sai thứ tự."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_id = 0
        self._waiting: dict[int, tuple[int, Queue[dict[str, Any]]]] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._waiting)

    def next_id(self) -> int:
        # ID không lặp lại khi watchdog thay tiến trình. Chưa đăng ký
        # người nhận ở đây vì mã hóa tham số có thể thất bại.
        with self._lock:
            self._last_id += 1
            return self._last_id

    def register(self, request_id: int, generation: int) -> Queue[dict[str, Any]]:
        response: Queue[dict[str, Any]] = Queue(maxsize=1)
        with self._lock:
            self._waiting[request_id] = (generation, response)
        return response

    def discard(self, request_id: int) -> None:
        with self._lock:
            self._waiting.pop(request_id, None)

    def deliver(self, generation: int, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if type(request_id) is not int:
            return
        with self._lock:
            entry = self._waiting.get(request_id)
            if entry is None or entry[0] != generation:
                return
            del self._waiting[request_id]
        entry[1].put_nowait(message)

    def fail(self, error: str, *, generation: int | None = None) -> None:
        """Khi một reader dừng, chỉ đánh thức các lệnh thuộc tiến trình đó."""
        with self._lock:
            failed = [
                request_id
                for request_id, (owner, _) in self._waiting.items()
                if generation is None or owner == generation
            ]
            responses = [self._waiting.pop(request_id)[1] for request_id in failed]
        for response in responses:
            response.put_nowait({"ok": False, "error": error})
