"""Vòng đời subprocess, luồng pipe stdin/stdout/stderr và JSON-RPC client cho Go bridge."""

from __future__ import annotations

import asyncio
import itertools
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any, Optional, TypeVar

from _core._console import safe_print as _safe_print
from _core._http import current_account_transport
from _core._metrics import BotMetrics
from _core._transport import AccountTransport
from _messaging._bridge_binary import expected_bridge_version
from _messaging._bridge_errors import (
    BridgeError,
    BridgeStartupError,
    _BRIDGE_PROTOCOL_VERSION,
    _BRIDGE_REQUIRED_CAPABILITIES,
    _FAILURE_CLASS_BY_CODE,
    _MESSAGE_SEND_METHODS,
    _SAFE_BRIDGE_FAILURE_CODES,
    _TERMINAL_CONNECTION_ERRORS,
    _BridgeConnectionError,
    _classify_bridge_connection_error,
)
from _messaging._bridge_redaction import (
    _is_valid_bridge_event,
    _redact_bridge_text,
)
from _messaging._reconnect import ReconnectPolicy

_T = TypeVar("_T")


@dataclass(slots=True)
class _WriteRequest:
    line: bytes
    result: Queue[BaseException | None]
    cancelled: threading.Event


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
    ) -> None:
        self.events: Queue[dict[str, Any]] = Queue(maxsize=self.MAX_EVENT_QUEUE_SIZE)
        self._event_queue_lock = threading.Lock()
        self._dropped_event_count = 0
        self._next_id = itertools.count(1)
        self._pending: dict[int, tuple[int, Queue[dict[str, Any]]]] = {}
        self._pending_lock = threading.Lock()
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
        self._binary = binary
        self._command = tuple(command) if command is not None else (str(binary),)
        if not self._command:
            raise ValueError("bridge command must not be empty")
        self._log_stderr = log_stderr
        self._generation = 0
        self._proc: subprocess.Popen[bytes]
        self._reader: threading.Thread
        self._stderr_thread: threading.Thread
        self._writer: threading.Thread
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
    def dropped_event_count(self) -> int:
        """Số event cũ đã bị loại để giữ queue bridge có giới hạn."""
        with self._event_queue_lock:
            return self._dropped_event_count

    def _enqueue_event(self, event: dict[str, Any]) -> None:
        """Không block reader RPC; khi đầy, loại event cũ nhất.

        Drop-oldest giữ state/event mới nhất và tránh deadlock response RPC.
        Counter cùng log lũy thừa hai tạo telemetry mà không lộ payload hoặc
        tự biến một đợt event storm thành log storm.
        """
        if self._account_transport is not None and event.get("type") == "disconnected":
            data = event.get("data")
            if isinstance(data, dict) and data.get("failureCode") in (
                "auth_failed",
                "checkpoint_required",
            ):
                self._account_transport._require_auth()
        dropped = False
        with self._event_queue_lock:
            while True:
                try:
                    self.events.put_nowait(event)
                    break
                except Full:
                    try:
                        self.events.get_nowait()
                    except Empty:
                        continue
                    self._dropped_event_count += 1
                    dropped = True
            dropped_count = self._dropped_event_count

        if dropped and self._metrics is not None:
            self._metrics._dropped_event()
        if dropped and dropped_count & (dropped_count - 1) == 0:
            _safe_print(
                "[bridge] event queue full; dropped "
                f"{dropped_count} oldest event(s) (payload hidden)",
                file=sys.stderr,
            )

    def _spawn(self) -> int:
        """Spawn một generation mới và gắn reader vào đúng process đó."""
        proc: subprocess.Popen[bytes] | None = None
        started_threads: list[threading.Thread] = []
        try:
            with self._state_lock:
                if self._closed or self._stop_event.is_set():
                    raise BridgeError("bridge process is closing")
                proc = subprocess.Popen(
                    list(self._command),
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
                self._writer_queue = Queue()
                self._write_lock = threading.Lock()
                self._reader = threading.Thread(
                    target=self._read_loop,
                    args=(proc, generation, self._writer_queue),
                    daemon=True,
                    name=f"bridge-reader-{generation}",
                )
                self._stderr_thread = threading.Thread(
                    target=self._drain_stderr,
                    args=(proc,),
                    daemon=True,
                    name=f"bridge-stderr-{generation}",
                )
                self._writer = threading.Thread(
                    target=self._write_loop,
                    args=(proc, generation, self._writer_queue, self._write_lock),
                    daemon=True,
                    name=f"bridge-writer-{generation}",
                )
                self._reader.start()
                started_threads.append(self._reader)
                self._stderr_thread.start()
                started_threads.append(self._stderr_thread)
                self._writer.start()
                started_threads.append(self._writer)
                return generation
        except BaseException:
            # Popen đã thành công nhưng khởi tạo reader có thể vẫn lỗi (ví dụ
            # runtime từ chối tạo thread). Không được để subprocess mồ côi.
            if proc is not None:
                self._terminate_process(proc, graceful_timeout=0.0)
            for thread in started_threads:
                thread.join(timeout=1.0)
            raise

    # ------------------------------------------------------------------
    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        pending = bytearray()
        discarding = False
        while True:
            try:
                chunk = proc.stderr.read(self.STDERR_READ_CHUNK_BYTES)
            except (OSError, ValueError):
                # Đóng pipe trong shutdown có thể đánh thức reader bằng lỗi.
                if self._log_stderr and not self._stop_event.is_set():
                    _safe_print(
                        "[bridge stderr] read failed (details hidden)", file=sys.stderr
                    )
                return
            if not chunk:
                break
            if not self._log_stderr:
                continue

            start = 0
            while start < len(chunk):
                newline = chunk.find(b"\n", start)
                end = len(chunk) if newline < 0 else newline
                if not discarding:
                    if len(pending) + end - start > self.MAX_STDERR_LINE_BYTES:
                        pending.clear()
                        discarding = True
                        # Không log prefix/tail: secret có thể nằm qua ranh giới
                        # chunk hoặc là field của một JSON line chưa hoàn chỉnh.
                        _safe_print(
                            "[bridge stderr] discarded oversized log line "
                            "(content hidden)",
                            file=sys.stderr,
                        )
                    else:
                        pending.extend(chunk[start:end])
                if newline < 0:
                    break
                if not discarding:
                    self._log_stderr_line(pending)
                pending.clear()
                discarding = False
                start = newline + 1

        if pending and not discarding:
            self._log_stderr_line(pending)

    @staticmethod
    def _log_stderr_line(raw: bytearray) -> None:
        # Decode cả dòng để không làm hỏng UTF-8 bị chia giữa hai lần đọc.
        line = raw.decode("utf-8", errors="replace").rstrip()
        try:
            redacted = _redact_bridge_text(line)
        except RecursionError:
            # JSON lồng quá sâu vẫn có thể nhỏ hơn giới hạn byte của dòng.
            redacted = "discarded malformed log line (content hidden)"
        _safe_print(f"[bridge stderr] {redacted}", file=sys.stderr)

    @staticmethod
    def _fail_queued_writes(
        requests: Queue[_WriteRequest | None],
        error: BaseException,
    ) -> None:
        while True:
            try:
                queued = requests.get_nowait()
            except Empty:
                return
            if queued is not None and not queued.cancelled.is_set():
                queued.result.put(error)

    def _write_loop(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        requests: Queue[_WriteRequest | None],
        write_lock: threading.Lock,
    ) -> None:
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
                    remaining = memoryview(request.line)
                    while remaining:
                        if request.cancelled.is_set():
                            raise BridgeError("request cancelled during bridge write")
                        if self._stop_event.is_set() or not self._is_current_generation(
                            proc, generation
                        ):
                            raise BridgeError(
                                "bridge generation changed during request write"
                            )
                        written = proc.stdin.write(remaining)
                        if written is None or written <= 0:
                            raise BridgeError("bridge pipe accepted zero bytes")
                        remaining = remaining[written:]
                    proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError, BridgeError) as exc:
                error = (
                    exc
                    if isinstance(exc, BridgeError)
                    else BridgeError(f"write failed: {exc}")
                )
                self._taint_generation(proc, generation)
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            request.result.put(None)

    def _is_current_generation(
        self, proc: subprocess.Popen[bytes], generation: int
    ) -> bool:
        with self._state_lock:
            return self._proc is proc and self._generation == generation

    def _taint_generation(self, proc: subprocess.Popen[bytes], generation: int) -> None:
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
    ) -> None:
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
                    with self._state_lock:
                        if (
                            self._proc is proc
                            and self._generation == generation
                            and not self._stop_event.is_set()
                        ):
                            self._enqueue_event(event)
                    continue

                mid = msg.get("id")
                if type(mid) is not int:
                    continue
                with self._pending_lock:
                    pending = self._pending.get(mid)
                    if pending is not None and pending[0] == generation:
                        self._pending.pop(mid, None)
                    else:
                        pending = None
                if pending is not None:
                    pending[1].put(msg)
        except (OSError, ValueError) as exc:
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
    ) -> None:
        # Mỗi reader giữ queue của chính generation đó. Reader cũ tuyệt đối
        # không được lấy queue global rồi vô tình dừng writer generation mới.
        self._taint_generation(proc, generation)
        writer_queue.put(None)
        self._fail_pending_generation(generation, "bridge exited")
        with self._state_lock:
            if (
                self._proc is proc
                and self._generation == generation
                and not self._stop_event.is_set()
            ):
                self._enqueue_event(
                    {"type": "closed", "data": {"generation": generation}}
                )

    def _fail_pending_generation(self, generation: int, error: str) -> None:
        failed: list[Queue[dict[str, Any]]] = []
        with self._pending_lock:
            for request_id, (request_generation, queue) in list(self._pending.items()):
                if request_generation == generation:
                    self._pending.pop(request_id, None)
                    failed.append(queue)
        for queue in failed:
            queue.put({"ok": False, "error": error})

    def _snapshot_process(self) -> tuple[subprocess.Popen[bytes], int]:
        with self._state_lock:
            if self._closed or self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                raise BridgeError("bridge process is not running")
            return proc, generation

    def _begin_recovery_transaction(self) -> None:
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

    def _end_recovery_transaction(self) -> None:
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
    ) -> dict[str, Any]:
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
            self._active_rpc_calls += 1
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BridgeError(f"{method} timed out waiting for bridge availability")
            if (
                self._send_permitted is not None
                and method in _MESSAGE_SEND_METHODS
                and not self._send_permitted()
            ):
                raise BridgeError("Account lease no longer permits sending")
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
                and result.get("deliveryStatus") != "unknown"
            ):
                self._metrics._sent_message()
            return result
        finally:
            with self._rpc_condition:
                self._active_rpc_calls -= 1
                self._rpc_condition.notify_all()

    def _call_blocking_impl(
        self, method: str, params: Optional[dict], timeout: float
    ) -> dict[str, Any]:
        if timeout <= 0:
            raise ValueError("RPC timeout must be greater than zero")
        deadline = time.monotonic() + timeout
        proc, generation = self._snapshot_process()

        rid = next(self._next_id)
        q: Queue[dict[str, Any]] = Queue(maxsize=1)
        with self._pending_lock:
            self._pending[rid] = (generation, q)

        payload = {"id": rid, "method": method, "params": params or {}}
        try:
            line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        except (TypeError, ValueError) as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method}: request is not JSON serializable") from exc
        if len(line) > self.MAX_RPC_REQUEST_BYTES:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method}: request exceeds the 150 MiB JSON-RPC limit")
        write_request = _WriteRequest(
            line=line,
            result=Queue(maxsize=1),
            cancelled=threading.Event(),
        )
        with self._state_lock:
            if (
                self._closed
                or self._stop_event.is_set()
                or self._proc is not proc
                or self._generation != generation
            ):
                with self._pending_lock:
                    self._pending.pop(rid, None)
                raise BridgeError("bridge generation changed before request write")
            # Enqueue cùng critical section với generation validation. Vì Queue
            # không bounded, put không block; close() chỉ có thể xếp sentinel
            # sau mọi request đã được chấp nhận.
            self._writer_queue.put(write_request)
        try:
            write_error = write_request.result.get(
                timeout=max(0.0, deadline - time.monotonic())
            )
        except Empty:
            self._taint_generation(proc, generation)
            write_request.cancelled.set()
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method} timed out after {timeout}s")
        if write_error is not None:
            with self._pending_lock:
                self._pending.pop(rid, None)
            if isinstance(write_error, BridgeError):
                raise write_error
            raise BridgeError(f"write failed: {write_error}") from write_error

        try:
            resp = q.get(timeout=max(0.0, deadline - time.monotonic()))
        except Empty:
            self._taint_generation(proc, generation)
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method} timed out after {timeout}s")

        response_ok = resp.get("ok")
        if response_ok is False:
            raw_error_code = resp.get("errorCode")
            if isinstance(raw_error_code, str):
                error_code = (
                    raw_error_code
                    if raw_error_code in _SAFE_BRIDGE_FAILURE_CODES
                    else "unknown"
                )
                retryable = resp.get("retryable")
                raise _BridgeConnectionError(
                    error_code,
                    retryable=retryable if isinstance(retryable, bool) else None,
                    permanent=retryable is False,
                )
            error = resp.get("error")
            detail = error if isinstance(error, str) and error else "unknown"
            raise BridgeError(f"{method}: {detail}")
        if response_ok is not True:
            raise BridgeError(f"{method}: malformed bridge response status")
        data = resp.get("data")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise BridgeError(f"{method}: malformed bridge response data")
        return data

    async def call(
        self,
        method: str,
        params: Optional[dict] = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        """Chờ JSON-RPC trong worker thread để không chặn event loop."""
        return await asyncio.to_thread(self.call_blocking, method, params, timeout)

    def _validate_contract(self, *, health_probe: bool = False) -> dict[str, Any]:
        call = self._call_blocking_impl if health_probe else self.call_blocking
        timeout = self.HEALTH_RPC_TIMEOUT if health_probe else self.CONTRACT_TIMEOUT
        hello = call("hello", None, timeout)
        protocol_version = hello.get("protocolVersion")
        if (
            type(protocol_version) is not int
            or protocol_version != _BRIDGE_PROTOCOL_VERSION
        ):
            raise BridgeError("bridge protocol version is incompatible")
        package_prefix = __name__.rpartition(".")[0]
        facade_ns = sys.modules.get(f"{package_prefix}._listening_e2ee")
        expected_version = expected_bridge_version(_ns=facade_ns)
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
        if (
            self._reconnect_policy is not None
            and "structuredConnectionStatus" not in raw_capabilities
        ):
            raise BridgeError(
                "bridge capabilities do not include structuredConnectionStatus; "
                "build the bridge from the same source checkout"
            )
        return hello

    def _wait_for_connection(self, *, require_e2ee: bool, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        last_status: dict[str, Any] = {}
        while not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                required = "E2EE" if require_e2ee else "regular"
                raise BridgeError(f"{required} connection did not become ready")
            last_status = self.call_blocking(
                "isConnected",
                timeout=min(self.HEALTH_RPC_TIMEOUT, max(0.1, remaining)),
            )
            regular_ready = last_status.get("connected") is True
            e2ee_ready = last_status.get("e2eeConnected") is True
            failure = self._status_connection_error(last_status)
            if failure is not None:
                raise failure
            if regular_ready and (not require_e2ee or e2ee_ready):
                return
            self._stop_event.wait(min(self.CONNECTION_POLL_INTERVAL, remaining))
        raise BridgeError("bridge process is closing")

    @staticmethod
    def _status_connection_error(
        status: dict[str, Any],
    ) -> _BridgeConnectionError | None:
        raw_code = status.get("failureCode")
        failure_code = (
            raw_code
            if isinstance(raw_code, str) and raw_code in _SAFE_BRIDGE_FAILURE_CODES
            else ""
        )
        retryable_value = status.get("retryable")
        retryable = retryable_value if isinstance(retryable_value, bool) else None
        permanent = status.get("permanent") is True
        classification = _FAILURE_CLASS_BY_CODE.get(failure_code)
        if (
            classification in _TERMINAL_CONNECTION_ERRORS
            or permanent
            or retryable is False
        ):
            return _BridgeConnectionError(
                failure_code or "unknown",
                retryable=retryable,
                permanent=permanent,
            )
        return None

    def connect_client(
        self,
        connect_cfg: dict[str, Any],
        *,
        enable_e2ee: bool,
        reconnect_policy: ReconnectPolicy | None = None,
        on_retry: Callable[[str, int, float], None] | None = None,
    ) -> dict[str, Any]:
        """Validate contract and establish every requested transport."""
        if reconnect_policy is not None:
            # An explicit policy opts into the structured status contract.
            # Keep legacy direct ``_BridgeProcess`` callers compatible only
            # when they do not request the new reconnect behavior.
            self._reconnect_policy = reconnect_policy
        policy = reconnect_policy or self._reconnect_policy
        replacement_attempt = 0
        self._begin_recovery_transaction()
        try:
            while True:
                try:
                    return self._connect_client_generation(
                        connect_cfg,
                        enable_e2ee=enable_e2ee,
                        policy=policy,
                        on_retry=on_retry,
                    )
                except BridgeStartupError as exc:
                    if not self._generation_requires_replacement():
                        raise
                    if self._memory_only_e2ee and self._new_client_started:
                        loss = _BridgeConnectionError(
                            "device_state_lost", retryable=False, permanent=True
                        )
                        raise BridgeStartupError(exc.phase, loss) from loss
                    replacement_attempt += 1
                    if policy is None or not policy.allows(replacement_attempt):
                        raise
                    delay = policy.delay(replacement_attempt)
                    if on_retry is not None:
                        on_retry("network", replacement_attempt, delay)
                    if self._stop_event.wait(delay):
                        raise BridgeError("bridge process is closing") from exc
                    failed_proc: subprocess.Popen[bytes] | None
                    try:
                        failed_proc, _ = self._snapshot_process()
                    except BridgeError:
                        failed_proc = getattr(self, "_proc", None)
                    if failed_proc is not None:
                        self._terminate_process(failed_proc)
                    self._spawn()
                    self._client_initialized = False
                    self._new_client_started = False
        finally:
            self._end_recovery_transaction()

    def _connect_client_generation(
        self,
        connect_cfg: dict[str, Any],
        *,
        enable_e2ee: bool,
        policy: ReconnectPolicy | None,
        on_retry: Callable[[str, int, float], None] | None,
    ) -> dict[str, Any]:
        contract = self._run_startup_phase_with_retry(
            "contract", self._validate_contract, policy=policy, on_retry=on_retry
        )
        if connect_cfg.get("proxy") and "accountProxy" not in contract["capabilities"]:
            raise BridgeError("Bridge chưa hỗ trợ proxy theo tài khoản.")
        self._memory_only_e2ee = bool(
            enable_e2ee and connect_cfg.get("e2eeMemoryOnly") is True
        )
        self._new_client_started = True
        self._run_startup_phase(
            "new client",
            lambda: self.call_blocking(
                "newClient", connect_cfg, timeout=self.NEW_CLIENT_TIMEOUT
            ),
        )
        self._client_initialized = True
        info = self._run_startup_phase_with_retry(
            "regular connect",
            lambda: self.call_blocking("connect", timeout=self.REGULAR_CONNECT_TIMEOUT),
            policy=policy,
            on_retry=on_retry,
        )
        self._run_startup_phase_with_retry(
            "regular ready",
            lambda: self._wait_for_connection(
                require_e2ee=False,
                timeout=self.REGULAR_READY_TIMEOUT,
            ),
            policy=policy,
            on_retry=on_retry,
        )
        if enable_e2ee:
            self._run_startup_phase_with_retry(
                "E2EE connect",
                lambda: self.call_blocking(
                    "connectE2EE", timeout=self.E2EE_CONNECT_TIMEOUT
                ),
                policy=policy,
                on_retry=on_retry,
            )
            self._run_startup_phase_with_retry(
                "E2EE ready",
                lambda: self._wait_for_connection(
                    require_e2ee=True,
                    timeout=self.E2EE_READY_TIMEOUT,
                ),
                policy=policy,
                on_retry=on_retry,
            )
        return info

    def _generation_requires_replacement(self) -> bool:
        with self._state_lock:
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                return True
        with self._rpc_condition:
            return self._timed_out_generation == generation

    @classmethod
    def startup_timeout(cls, *, enable_e2ee: bool) -> float:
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

    @staticmethod
    def _run_startup_phase(phase: str, action: Callable[[], _T]) -> _T:
        try:
            return action()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            raise BridgeStartupError(phase, exc) from exc

    def _run_startup_phase_with_retry(
        self,
        phase: str,
        action: Callable[[], _T],
        *,
        policy: ReconnectPolicy | None,
        on_retry: Callable[[str, int, float], None] | None,
    ) -> _T:
        attempt = 0
        while True:
            try:
                return self._run_startup_phase(phase, action)
            except BridgeStartupError as exc:
                reason = _classify_bridge_connection_error(exc)
                if self._generation_requires_replacement():
                    raise
                attempt += 1
                if reason != "network" or policy is None or not policy.allows(attempt):
                    raise
                delay = policy.delay(attempt)
                if on_retry is not None:
                    on_retry(reason, attempt, delay)
                if self._stop_event.wait(delay):
                    raise BridgeError("bridge process is closing") from exc

    def _terminate_process(
        self, proc: subprocess.Popen[bytes], *, graceful_timeout: float = 1.0
    ) -> None:
        with self._state_lock:
            current_proc = getattr(self, "_proc", None)
            generation = self._generation if current_proc is proc else None
            writer_queue = self._writer_queue if current_proc is proc else None
        if writer_queue is not None:
            writer_queue.put(None)
        if proc.poll() is not None:
            if generation is not None:
                self._fail_pending_generation(generation, "bridge terminated")
            return
        try:
            proc.terminate()
            proc.wait(timeout=graceful_timeout)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                return
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            if generation is not None:
                self._fail_pending_generation(generation, "bridge terminated")

    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            proc = self._proc
            watchdog = self._watchdog_thread
        with self._rpc_condition:
            self._rpc_condition.notify_all()

        with self._state_lock:
            writer_queue = self._writer_queue
            write_lock = self._write_lock
        writer_queue.put(None)

        if proc.poll() is None:
            acquired_write_lock = write_lock.acquire(
                timeout=self.CLOSE_WRITE_LOCK_TIMEOUT
            )
            if acquired_write_lock:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    write_lock.release()
            else:
                self._terminate_process(proc, graceful_timeout=0.0)
            if proc.poll() is None:
                try:
                    proc.wait(timeout=self.CLOSE_GRACEFUL_TIMEOUT)
                except subprocess.TimeoutExpired:
                    self._terminate_process(proc, graceful_timeout=0.0)

        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=(2 * self.HEALTH_RPC_TIMEOUT) + 1.0)
        with self._state_lock:
            self._connect_cfg = {}

        failed: list[Queue[dict[str, Any]]] = []
        with self._pending_lock:
            for _, queue in self._pending.values():
                failed.append(queue)
            self._pending.clear()
        for queue in failed:
            queue.put({"ok": False, "error": "bridge closed"})


__all__ = [
    "_BridgeRPCProcess",
    "_WriteRequest",
]
