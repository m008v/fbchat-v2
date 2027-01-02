"""Vòng đời subprocess, luồng pipe stdin/stdout/stderr và JSON-RPC client cho Go bridge."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Optional

from _core._console import safe_print as _safe_print
from _core._http import current_account_transport
from _core._metrics import BotMetrics
from _core._transport import AccountTransport
from _messaging._bridge_binary import (
    bridge_launch_verifier,
    expected_bridge_version,
)
from _messaging._bridge_errors import (
    BridgeError,
    DELIVERY_STATUS_UNKNOWN,
    _MESSAGE_SEND_METHODS,
    _MUTATING_METHODS,
    _BridgeConnectionError,
    _decode_bridge_response,
    _status_connection_error,
    _terminal_event_reason,
    _validate_bridge_hello,
)
from _messaging._bridge_event_queue import _BridgeEventQueue, _recovery_marker
from _messaging._bridge_pipes import close_process_pipes, drain_stderr, request_eof
from _messaging._bridge_redaction import (
    _is_valid_bridge_event,
    _redact_bridge_text,
)
from _messaging._bridge_rpc import _PendingRPCs, _encode_request
from _messaging._bridge_startup import _BridgeStartup
from _messaging._reconnect import ReconnectPolicy

_E2EE_SEND_DEADLINE_ERROR = "sendE2EEMessage deadline expired before bridge write"
_LEASE_ERROR = "Account lease no longer permits sending"


@dataclass(slots=True, repr=False)
class _WriteRequest:
    line: bytes
    result: Queue[BaseException | None] = field(
        default_factory=lambda: Queue(maxsize=1)
    )
    cancelled: threading.Event = field(default_factory=threading.Event)
    send_deadline: tuple[float, int] | None = None
    method: str = ""

    def expired(self) -> bool:  # So hạn gửi với giờ hệ thống và đồng hồ đơn điệu.
        if self.send_deadline is None:
            return False
        monotonic_deadline, unix_ms = self.send_deadline
        return time.monotonic() >= monotonic_deadline or time.time() * 1000 >= unix_ms


class _BridgeRPCProcess:
    """Quản lý tiến trình con `fbchat-bridge-e2ee` và kênh JSON-RPC qua stdin/stdout."""

    MAX_RETRIES: int = 5
    BASE_BACKOFF: float = 2.0
    HEALTH_INTERVAL: float = 5.0
    HEALTH_RPC_TIMEOUT: float = 5.0
    UNHEALTHY_CHECK_LIMIT: int = 3
    STABLE_UPTIME: float = 60.0
    CONTRACT_TIMEOUT: float = 5.0
    NEW_CLIENT_TIMEOUT: float = 30.0
    REGULAR_CONNECT_TIMEOUT: float = 120.0
    REGULAR_READY_TIMEOUT: float = 90.0
    E2EE_CONNECT_TIMEOUT: float = 60.0
    E2EE_READY_TIMEOUT: float = 60.0
    STARTUP_TIMEOUT_MARGIN: float = 30.0
    CONNECTION_POLL_INTERVAL: float = 0.25
    CLOSE_WRITE_LOCK_TIMEOUT: float = 0.1
    CLOSE_GRACEFUL_TIMEOUT: float = 1.0
    MAX_RPC_REQUEST_BYTES: int = 150 * 1024 * 1024
    MAX_EVENT_QUEUE_SIZE: int = 1000
    _CONNECTION_EVENTS = frozenset(
        {"ready", "reconnected", "disconnected", "e2eeConnected", "closed"}
    )
    MAX_STDERR_LINE_BYTES: int = 64 * 1024
    STDERR_READ_CHUNK_BYTES: int = 4 * 1024
    _account_transport: AccountTransport | None = None
    _metrics: BotMetrics | None = None
    _send_permitted: Callable[[], bool] | None = None

    def __init__(
        self,
        binary: Path,
        *,
        log_stderr: bool = False,
        command: Sequence[str] | None = None,
        reconnect_policy: ReconnectPolicy | None = None,
    ) -> None:  # Tạo hàng đợi RPC và khởi chạy bridge.
        self.events = _BridgeEventQueue(maxsize=self.MAX_EVENT_QUEUE_SIZE)
        self._event_queue_lock = threading.Lock()
        self._terminal_reason: str | None = None
        self._on_terminal: Callable[[str], None] | None = None
        self._connection_revision = 0
        self._dropped_event_count = 0
        self._pending = _PendingRPCs()
        self._write_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._rpc_condition = threading.Condition()
        self._active_rpc_calls = 0
        self._health_probe_active = False
        self._timed_out_generation: int | None = None
        self._recovery_owner: int | None = None
        self._recovery_depth = 0
        self._closed = False
        self._stop_event = threading.Event()
        command = tuple(command) if command is not None else (str(binary),)
        if not command:
            raise ValueError("bridge command must not be empty")
        self._binary = Path(command[0]).absolute()
        self._command = (str(self._binary), *command[1:])
        self._verify_binary = bridge_launch_verifier(
            self._binary, _ns=sys.modules.get(f"{__package__}._listening_e2ee")
        )
        self._log_stderr = log_stderr
        self._generation = 0
        self._proc: subprocess.Popen[bytes]
        self._reader: threading.Thread
        self._stderr_thread: threading.Thread
        self._writer: threading.Thread
        self._pipe_threads: list[threading.Thread] = []
        self._writer_queue: Queue[_WriteRequest | None]
        self._watchdog_thread: threading.Thread | None = None
        self._connect_cfg: dict[str, Any] = {}
        self._enable_e2ee = True
        self._reconnect_policy = reconnect_policy
        self._client_initialized = False
        self._new_client_started = False
        self._memory_only_e2ee = False
        self._account_transport = current_account_transport()

        self._spawn()

    @property
    def dropped_event_count(self) -> int:  # Đếm sự kiện bị loại vì hàng đợi đầy.
        """Số event cũ đã bị loại để giữ queue bridge có giới hạn."""
        with self._event_queue_lock:
            return self._dropped_event_count

    def _enqueue_event(
        self,
        event: dict[str, Any],
        *,
        probe_revision: int | None = None,
        origin: tuple[subprocess.Popen[bytes], int] | None = None,
        require_live: bool = False,
    ) -> None:  # Lọc sự kiện cũ và bảo toàn tín hiệu dừng.
        """Khi đầy, loại event cũ nhất để reader tiếp tục xử lý phản hồi RPC."""
        # Sender độc lập tắt retry lúc khởi tạo nhưng không có poll loop.
        policy = self._reconnect_policy if self._on_terminal is not None else None
        reason = _terminal_event_reason(event, policy)
        kind = event.get("type")
        with self._state_lock, self._event_queue_lock:
            if origin is not None:
                proc, generation = origin
                current = self._proc is proc and self._generation == generation
                if require_live and (
                    not current
                    or self._timed_out_generation == generation
                    or proc.poll() is not None
                    or self._stop_event.is_set()
                    or self._terminal_reason is not None
                ):
                    raise BridgeError("bridge process exited")
                if not current:
                    return
            if self._stop_event.is_set():
                return
            if reason == "auth_required" and kind == "disconnected":
                if self._account_transport is not None:
                    self._account_transport._require_auth()
            # Sau lỗi cuối cùng, reader có thể vẫn nhận dữ liệu từ kênh còn
            # sống. Không để các event đó đẩy tín hiệu dừng ra khỏi queue.
            if self._terminal_reason is not None:
                return
            if probe_revision not in (None, self._connection_revision):
                return
            self._terminal_reason = reason
            if kind in self._CONNECTION_EVENTS or _recovery_marker(event) is not None:
                self._connection_revision += 1
            dropped = self.events.put_latest(event)
            if dropped:
                self._dropped_event_count += 1
            dropped_count = self._dropped_event_count

        if reason is not None and self._on_terminal is not None:
            self._on_terminal(reason)
        if dropped and self._metrics is not None:
            self._metrics._dropped_event()
        if dropped and dropped_count & (dropped_count - 1) == 0:
            _safe_print(
                "[bridge] event queue full; dropped "
                f"{dropped_count} oldest event(s) (payload hidden)",
                file=sys.stderr,
            )

    def _spawn(self) -> int:  # Chạy bridge mới với các luồng đọc ghi riêng.
        """Spawn một generation mới và gắn reader vào đúng process đó."""
        if self._stop_event.is_set():
            raise BridgeError("bridge process is closing")
        # Đọc file ngoài khóa để close() có thể hủy lượt khởi động đang chờ.
        self._verify_binary()
        proc: subprocess.Popen[bytes] | None = None
        try:
            with self._state_lock:
                if self._closed or self._stop_event.is_set() or self._terminal_reason:
                    raise BridgeError("bridge process is closing")
                proc = subprocess.Popen(
                    list(self._command),
                    executable=str(self._binary),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                if self._stop_event.is_set():
                    raise BridgeError("bridge process is closing")

                self._generation += 1
                generation = self._generation
                with self._rpc_condition:
                    self._timed_out_generation = None
                self._proc = proc
                self._pipe_threads = []
                self._writer_queue = Queue()
                self._write_lock = threading.Lock()
                self._reader = threading.Thread(
                    target=self._read_loop,
                    args=(proc, generation, self._writer_queue),
                    daemon=True,
                    name=f"bridge-reader-{generation}",
                )
                self._stderr_thread = threading.Thread(
                    target=drain_stderr,
                    args=(proc,),
                    kwargs={
                        "stop_event": self._stop_event,
                        "log_stderr": self._log_stderr,
                        "chunk_size": self.STDERR_READ_CHUNK_BYTES,
                        "line_limit": self.MAX_STDERR_LINE_BYTES,
                    },
                    daemon=True,
                    name=f"bridge-stderr-{generation}",
                )
                self._writer = threading.Thread(
                    target=self._write_loop,
                    args=(proc, generation, self._writer_queue, self._write_lock),
                    daemon=True,
                    name=f"bridge-writer-{generation}",
                )
                for worker in (self._reader, self._stderr_thread, self._writer):
                    worker.start()
                    self._pipe_threads.append(worker)
                return generation
        except BaseException:
            # Popen đã thành công nhưng khởi tạo reader có thể vẫn lỗi (ví dụ
            # runtime từ chối tạo thread). Không được để subprocess mồ côi.
            if proc is not None:
                self._terminate_process(proc, graceful_timeout=0.0)
            raise

    # ------------------------------------------------------------------
    @staticmethod
    def _fail_queued_writes(
        requests: Queue[_WriteRequest | None],
        error: BaseException,
    ) -> None:  # Báo lỗi cho các lệnh còn chờ ghi.
        while True:
            try:
                queued = requests.get_nowait()
            except Empty:
                return
            if queued is not None and not queued.cancelled.is_set():
                queued.result.put(error)

    def _lease_allows(self, method: str) -> bool:  # Kiểm tra quyền ghi theo lease.
        return (
            method not in _MUTATING_METHODS
            or self._send_permitted is None
            or self._send_permitted()
        )

    def _write_loop(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        requests: Queue[_WriteRequest | None],
        write_lock: threading.Lock,
    ) -> None:  # Ghi tuần tự từng dòng RPC vào stdin của bridge.
        assert proc.stdin is not None
        while True:
            request = requests.get()
            if request is None:
                self._fail_queued_writes(
                    requests, BridgeError("bridge writer is closing")
                )
                return
            if request.cancelled.is_set():
                error = BridgeError("request cancelled before bridge write")
                self._taint_generation(proc, generation)
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            if self._stop_event.is_set() or not self._is_current_generation(
                proc, generation
            ):
                error = BridgeError("bridge generation changed before request write")
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            try:
                with write_lock:
                    if request.cancelled.is_set():
                        raise BridgeError("request cancelled before bridge write")
                    if self._stop_event.is_set() or not self._is_current_generation(
                        proc, generation
                    ):
                        raise BridgeError(
                            "bridge generation changed before request write"
                        )
                    if request.expired():
                        # No bytes were submitted. Other calls can still use this pipe.
                        request.result.put(BridgeError(_E2EE_SEND_DEADLINE_ERROR))
                        continue
                    # Chặn trước byte đầu tiên. Ngắt giữa dòng sẽ làm hỏng
                    # cả luồng JSON-RPC của các lệnh còn lại.
                    if not self._lease_allows(request.method):
                        request.result.put(BridgeError(_LEASE_ERROR))
                        continue
                    if self._terminal_reason and request.method in _MUTATING_METHODS:
                        request.result.put(
                            BridgeError(f"bridge stopped ({self._terminal_reason})")
                        )
                        continue
                    remaining = memoryview(request.line)
                    while remaining:
                        written = proc.stdin.write(remaining)
                        if written is None or written <= 0:
                            raise BrokenPipeError("bridge pipe accepted zero bytes")
                        remaining = remaining[written:]
                        if not remaining:
                            break
                        if request.cancelled.is_set():
                            raise BridgeError("request cancelled during bridge write")
                        if self._stop_event.is_set() or not self._is_current_generation(
                            proc, generation
                        ):
                            raise BridgeError(
                                "bridge generation changed during request write"
                            )
                    proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError, BridgeError) as exc:
                if isinstance(exc, BridgeError):
                    error = exc
                else:
                    error = BridgeError(f"write failed: {exc}")
                    error.__cause__ = exc
                self._taint_generation(proc, generation)
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            request.result.put(None)

    def _is_current_generation(
        self, proc: subprocess.Popen[bytes], generation: int
    ) -> bool:  # Đối chiếu tiến trình và số thế hệ.
        with self._state_lock:
            return self._proc is proc and self._generation == generation

    def _taint_generation(
        self, proc: subprocess.Popen[bytes], generation: int
    ) -> None:  # Chặn RPC mới khi kết quả lệnh trước chưa rõ.
        """Fail-fast new RPCs after an uncertain write/response outcome."""
        with self._state_lock:
            if (
                self._proc is not proc
                or self._generation != generation
                or self._stop_event.is_set()
            ):
                return
            with self._rpc_condition:
                self._timed_out_generation = generation
                self._rpc_condition.notify_all()

    def _read_loop(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        writer_queue: Queue[_WriteRequest | None],
    ) -> None:  # Tách sự kiện và phản hồi RPC từ stdout.
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    detail = (
                        _redact_bridge_text(f"{exc} :: {raw!r}")
                        if self._log_stderr
                        else "details hidden"
                    )
                    _safe_print(
                        f"[bridge] bad json ({len(raw)} bytes): {detail}",
                        file=sys.stderr,
                    )
                    continue

                if not isinstance(msg, dict):
                    detail = (
                        _redact_bridge_text(repr(msg))
                        if self._log_stderr
                        else "details hidden"
                    )
                    _safe_print(
                        f"[bridge] expected a JSON object: {detail}", file=sys.stderr
                    )
                    continue

                if "event" in msg:
                    event = msg["event"]
                    if not isinstance(event, dict) or not _is_valid_bridge_event(event):
                        detail = (
                            _redact_bridge_text(repr(event))
                            if self._log_stderr
                            else "details hidden"
                        )
                        _safe_print(
                            f"[bridge] invalid event shape: {detail}", file=sys.stderr
                        )
                        continue
                    self._enqueue_event(event, origin=(proc, generation))
                    continue

                self._pending.deliver(generation, msg)
        except (OSError, ValueError) as exc:
            # A terminal event callback may have closed this reader's own pipe.
            if self._stop_event.is_set() and getattr(proc.stdout, "closed", False):
                return
            detail = (
                _redact_bridge_text(str(exc)) if self._log_stderr else "details hidden"
            )
            _safe_print(f"[bridge] stdout read failed: {detail}", file=sys.stderr)
        finally:
            self._mark_generation_exited(proc, generation, writer_queue)

    def _mark_generation_exited(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        writer_queue: Queue[_WriteRequest | None],
    ) -> None:  # Dừng luồng ghi và báo lỗi RPC của tiến trình cũ.
        # Mỗi reader giữ queue của chính generation đó. Reader cũ tuyệt đối
        # không được lấy queue global rồi vô tình dừng writer generation mới.
        self._taint_generation(proc, generation)
        writer_queue.put(None)
        self._pending.fail("bridge process exited", generation=generation)
        self._enqueue_event(
            {"type": "closed", "data": {"generation": generation}},
            origin=(proc, generation),
        )

    def _snapshot_process(
        self,
    ) -> tuple[subprocess.Popen[bytes], int]:  # Lấy tiến trình còn chạy cùng số thế hệ.
        with self._state_lock:
            if self._closed or self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                raise BridgeError("bridge process is not running")
            return proc, generation

    def _begin_recovery_transaction(self) -> None:  # Chờ hết RPC rồi bắt đầu phục hồi.
        owner = threading.get_ident()
        with self._rpc_condition:
            while (
                (self._recovery_owner is not None and self._recovery_owner != owner)
                or self._health_probe_active
                or (self._recovery_owner is None and self._active_rpc_calls > 0)
            ) and not self._stop_event.is_set():
                self._rpc_condition.wait(timeout=0.1)
            if self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            self._recovery_owner = owner
            self._recovery_depth += 1

    def _end_recovery_transaction(self) -> None:  # Mở lại RPC sau lượt phục hồi cuối.
        owner = threading.get_ident()
        with self._rpc_condition:
            if self._recovery_owner != owner or self._recovery_depth <= 0:
                raise RuntimeError("bridge recovery transaction ownership mismatch")
            self._recovery_depth -= 1
            if self._recovery_depth == 0:
                self._recovery_owner = None
                self._rpc_condition.notify_all()

    # ------------------------------------------------------------------
    def call_blocking(
        self, method: str, params: Optional[dict] = None, timeout: float = 60.0
    ) -> dict[str, Any]:  # Kiểm tra quyền và chờ RPC trong thời hạn.
        if timeout <= 0:
            raise ValueError("RPC timeout must be greater than zero")
        deadline = time.monotonic() + timeout
        caller = threading.get_ident()
        with self._rpc_condition:
            while (
                self._health_probe_active
                or (self._recovery_owner is not None and self._recovery_owner != caller)
            ) and not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeError(
                        f"{method} timed out waiting for bridge availability"
                    )
                self._rpc_condition.wait(timeout=min(0.1, remaining))
            if self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            if self._timed_out_generation is not None:
                raise BridgeError(
                    "bridge generation is recovering after an RPC timeout"
                )
            if self._terminal_reason and method in _MUTATING_METHODS:
                raise BridgeError(f"bridge stopped ({self._terminal_reason})")
            self._active_rpc_calls += 1
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BridgeError(f"{method} timed out waiting for bridge availability")
            if not self._lease_allows(method):
                raise BridgeError(_LEASE_ERROR)
            if self._account_transport is not None:
                self._account_transport._admit_bridge_rpc(method, params or {})
            started = time.monotonic()
            try:
                result = self._call_blocking_impl(method, params, remaining)
            except _BridgeConnectionError as error:
                if self._account_transport is not None and error.failure_code in (
                    "auth_failed",
                    "checkpoint_required",
                ):
                    self._account_transport._require_auth()
                raise
            finally:
                if self._metrics is not None:
                    self._metrics._rpc_finished(time.monotonic() - started)
            if (
                self._metrics is not None
                and method in _MESSAGE_SEND_METHODS
                and result.get("messageId")
                and result.get("deliveryStatus") != DELIVERY_STATUS_UNKNOWN
            ):
                self._metrics._sent_message()
            return result
        finally:
            with self._rpc_condition:
                self._active_rpc_calls -= 1
                self._rpc_condition.notify_all()

    def _call_blocking_impl(
        self, method: str, params: Optional[dict], timeout: float
    ) -> dict[str, Any]:  # Dùng chung hạn chờ ghi và nhận phản hồi.
        if timeout <= 0:
            raise ValueError("RPC timeout must be greater than zero")
        started = time.monotonic()
        deadline = started + timeout
        send_deadline = None
        if method == "sendE2EEMessage":
            # Go reads RPCs serially. Its budget must include both queues and
            # leave time for a missing ACK to come back as an unknown delivery.
            send_timeout = timeout - min(10.0, timeout / 6)
            deadline_unix_ms = int((time.time() + send_timeout) * 1000)
            send_deadline = (started + send_timeout, deadline_unix_ms)
            params = {**(params or {}), "deadlineUnixMs": deadline_unix_ms}
        proc, generation = self._snapshot_process()

        request_id = self._pending.next_id()
        request = _WriteRequest(
            method=method,
            line=_encode_request(
                request_id, method, params, limit=self.MAX_RPC_REQUEST_BYTES
            ),
            send_deadline=send_deadline,
        )
        try:
            response = self._submit_rpc(proc, generation, request_id, request)
            try:
                write_error = request.result.get(
                    timeout=max(0.0, deadline - time.monotonic())
                )
                if write_error is not None:
                    if isinstance(write_error, BridgeError):
                        raise write_error
                    raise BridgeError(f"write failed: {write_error}") from write_error
                message = response.get(timeout=max(0.0, deadline - time.monotonic()))
            except Empty:
                self._taint_generation(proc, generation)
                request.cancelled.set()
                raise BridgeError(f"{method} timed out after {timeout}s")
            return _decode_bridge_response(method, message)
        finally:
            self._pending.discard(request_id)

    def _submit_rpc(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        request_id: int,
        request: _WriteRequest,
    ) -> Queue[dict[str, Any]]:  # Đăng ký nơi nhận rồi xếp hàng lệnh RPC.
        # Reader có thể đã dừng writer trong lúc mã hóa JSON, dù watchdog
        # chưa kịp thay tiến trình. Không xếp yêu cầu sau tín hiệu dừng.
        with self._state_lock:
            if request.expired():
                raise BridgeError(_E2EE_SEND_DEADLINE_ERROR)
            if (
                self._closed
                or self._stop_event.is_set()
                or self._proc is not proc
                or self._generation != generation
            ):
                raise BridgeError("bridge generation changed before request write")
            if proc.poll() is not None:
                raise BridgeError("bridge process exited")
            if self._timed_out_generation == generation:
                raise BridgeError(
                    "bridge generation is recovering after an RPC timeout"
                )
            response = self._pending.register(request_id, generation)
            self._writer_queue.put(request)
            return response

    async def call(
        self,
        method: str,
        params: Optional[dict] = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:  # Chạy RPC ở luồng riêng để tránh chặn asyncio.
        """Chờ JSON-RPC trong worker thread để không chặn event loop."""
        return await asyncio.to_thread(self.call_blocking, method, params, timeout)

    def _validate_contract(
        self, *, health_probe: bool = False
    ) -> dict[str, Any]:  # Gọi hello để kiểm tra tương thích với bridge.
        call = self._call_blocking_impl if health_probe else self.call_blocking
        timeout = self.HEALTH_RPC_TIMEOUT if health_probe else self.CONTRACT_TIMEOUT
        hello = call("hello", None, timeout)
        package_prefix = __name__.rpartition(".")[0]
        facade_ns = sys.modules.get(f"{package_prefix}._listening_e2ee")
        _validate_bridge_hello(
            hello,
            expected_version=expected_bridge_version(_ns=facade_ns),
            require_status=self._reconnect_policy is not None,
        )
        return hello

    def _wait_for_connection(
        self, *, require_e2ee: bool, timeout: float
    ) -> None:  # Chờ các kênh yêu cầu sẵn sàng trong thời hạn.
        deadline = time.monotonic() + timeout
        while not self._stop_event.is_set():
            if self._terminal_reason:
                raise BridgeError(f"bridge stopped ({self._terminal_reason})")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            last_status = self.call_blocking(
                "isConnected", timeout=min(self.HEALTH_RPC_TIMEOUT, remaining)
            )
            if self._terminal_reason:
                raise BridgeError(f"bridge stopped ({self._terminal_reason})")
            regular_ready = last_status.get("connected") is True
            e2ee_ready = last_status.get("e2eeConnected") is True
            failure = self._status_connection_error(last_status)
            if failure is not None:
                raise failure
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if regular_ready and (not require_e2ee or e2ee_ready):
                return
            self._stop_event.wait(min(self.CONNECTION_POLL_INTERVAL, remaining))
        if self._stop_event.is_set():
            raise BridgeError("bridge process is closing")
        required = "E2EE" if require_e2ee else "regular"
        raise BridgeError(f"{required} connection did not become ready")

    _status_connection_error = staticmethod(_status_connection_error)

    def connect_client(
        self,
        connect_cfg: dict[str, Any],
        *,
        enable_e2ee: bool,
        reconnect_policy: ReconnectPolicy | None = None,
        on_retry: Callable[[str, int, float], None] | None = None,
    ) -> dict[str, Any]:  # Khởi tạo client và kết nối các kênh đã chọn.
        """Validate contract and establish every requested transport."""
        if reconnect_policy is not None:
            # An explicit policy opts into the structured status contract.
            # Keep legacy direct ``_BridgeProcess`` callers compatible only
            # when they do not request the new reconnect behavior.
            self._reconnect_policy = reconnect_policy
        startup = _BridgeStartup(self, self._reconnect_policy, on_retry)
        self._begin_recovery_transaction()
        try:
            return startup.connect(connect_cfg, enable_e2ee=enable_e2ee)
        finally:
            self._end_recovery_transaction()

    def _replace_generation(self) -> None:  # Khởi chạy bridge thay tiến trình lỗi.
        with self._state_lock:
            failed_proc = self._proc
        self._terminate_process(failed_proc)
        self._spawn()
        self._client_initialized = False
        self._new_client_started = False

    def _generation_requires_replacement(
        self,
    ) -> bool:  # Phát hiện bridge đã dừng hoặc hết hạn chờ RPC.
        with self._state_lock:
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                return True
        with self._rpc_condition:
            return self._timed_out_generation == generation

    @classmethod
    def startup_timeout(cls, *, enable_e2ee: bool) -> float:  # Tính hạn chờ khởi động.
        """Hard ceiling above the sum of bounded startup phases."""
        timeout = (
            cls.CONTRACT_TIMEOUT
            + cls.NEW_CLIENT_TIMEOUT
            + cls.REGULAR_CONNECT_TIMEOUT
            + cls.REGULAR_READY_TIMEOUT
            + cls.STARTUP_TIMEOUT_MARGIN
        )
        if enable_e2ee:
            timeout += cls.E2EE_CONNECT_TIMEOUT + cls.E2EE_READY_TIMEOUT
        return timeout

    def _terminate_process(
        self,
        proc: subprocess.Popen[bytes],
        *,
        graceful_timeout: float = 1.0,
        send_eof: bool = False,
    ) -> None:  # Dừng tiến trình, đóng pipe và báo lỗi RPC còn chờ.
        with self._state_lock:
            current = getattr(self, "_proc", None) is proc
            generation = self._generation if current else None
            writer_queue = self._writer_queue if current else None
            workers = self._pipe_threads if current else ()
            write_lock = self._write_lock if current and send_eof else None
        if writer_queue is not None:
            writer_queue.put(None)
        try:
            if proc.poll() is not None:
                return
            if write_lock is not None and request_eof(
                proc,
                write_lock,
                lock_timeout=self.CLOSE_WRITE_LOCK_TIMEOUT,
                exit_timeout=self.CLOSE_GRACEFUL_TIMEOUT,
            ):
                return
            proc.terminate()
            proc.wait(timeout=graceful_timeout)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                if proc.poll() is None:
                    _safe_print(
                        f"[bridge] child shutdown failed ({type(exc).__name__})",
                        file=sys.stderr,
                    )
        finally:
            close_process_pipes(proc, workers)
            if generation is not None:
                self._pending.fail("bridge terminated", generation=generation)

    # ------------------------------------------------------------------
    def close(self) -> None:  # Đóng bridge, chờ watchdog và giải phóng RPC.
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            proc = self._proc
            watchdog = self._watchdog_thread
        with self._rpc_condition:
            self._rpc_condition.notify_all()

        self._terminate_process(proc, graceful_timeout=0.0, send_eof=True)
        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=(2 * self.HEALTH_RPC_TIMEOUT) + 1.0)
        with self._state_lock:
            self._connect_cfg = {}

        self._pending.fail("bridge closed")


__all__ = [
    "_BridgeRPCProcess",
    "_WriteRequest",
]
