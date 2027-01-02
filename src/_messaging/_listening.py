"""
Đường dẫn file:
  src/_messaging/_listening.py

Mục đích:
  - Khởi tạo luồng lắng nghe tin nhắn (MQTT/WebSockets) thường.

Cách hoạt động:
  - Nạp dependency/guard cần thiết, thực hiện các async HTTP requests tới API nội bộ hoặc GraphQL của Facebook.
  - Các thao tác request đều phải thông qua httpx.AsyncClient và module _core._utils để bảo đảm an toàn kết nối.
  - Payload gửi đi/nhận về được xử lý JSON cẩn thận, bắt lỗi try-except đầy đủ để tránh crash hệ thống.

File liên quan:
  - src/main.py và các entrypoint khác.
  - Phụ thuộc vào _core._session, _core._utils để khởi tạo và thao tác HTTP.

Author: @m008v (MinhHuyDev)
"""

from __future__ import annotations

import asyncio
import datetime
import ssl
import threading
import time
from collections import OrderedDict
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import paho.mqtt.client as mqtt

from _core._console import safe_print as _safe_print
from _core._http import (
    current_account_transport,
    normalize_proxy,
    resolve_account_proxy,
)
from _core._utils import generate_client_id, generate_session_id, json_minimal
from _features._thread import _all_thread_data
from _messaging._mqtt_client import connack_rc, mqtt_client_options
from _messaging._mqtt_payload import (
    body_from_delta,
    decode_sync_payload,
    fresh_body_results,
    sync_request,
)
from _messaging._mqtt_proxy import configure_mqtt_proxy, parse_mqtt_proxy
from _messaging._mqtt_receive import (
    DEFAULT_MESSAGE_QUEUE_MAXSIZE as DEFAULT_MESSAGE_QUEUE_MAXSIZE,
    _MessageQueue as _MessageQueue,
    _MessageReceiver,
    _validate_receive_timeout as _validate_receive_timeout,
)
from _messaging._reconnect import (
    ConnectionCallback,
    ConnectionFailure,
    ConnectionStateTracker,
    ReconnectPolicy,
    classify_connection_error,
    finish_listener_worker,
    run_listener_worker,
)

if TYPE_CHECKING:
    from _core._transport import AccountTransport

_CONNECT_TIMEOUT_SECONDS = 5.0
_MESSAGE_DEDUPE_TTL_SECONDS = 600.0
_MESSAGE_DEDUPE_MAXSIZE = 4096


class listeningEvent(_MessageReceiver):
    """Listener MQTT có queue giới hạn và API async không chặn event loop."""

    _fresh_body_results = staticmethod(fresh_body_results)
    _body_from_delta = staticmethod(body_from_delta)

    def __init__(
        self,
        dataFB: dict[str, Any],
        message_queue_maxsize: int = DEFAULT_MESSAGE_QUEUE_MAXSIZE,
        *,
        reconnect_policy: ReconnectPolicy | None = None,
        on_connection_state: ConnectionCallback | None = None,
        proxy: str | None = None,
    ) -> None:  # Cấu hình hàng đợi, proxy và kết nối lại MQTT.
        # Producers and readers compare deadlines against the same clock.
        super().__init__(message_queue_maxsize, clock=lambda: time.monotonic())
        self.bodyResults = self._fresh_body_results()
        self._pending_starts: set[threading.Event] = set()
        self.syncToken: str | None = None
        self.lastSeqID: int | None = None
        self.dataFB = dataFB
        self.fbt: dict[str, Any] = {}
        self.retry_count = 0
        self.max_retries = 3
        self.mqtt: mqtt.Client | None = None
        self._reconnect_requested = threading.Event()
        if reconnect_policy is not None and not isinstance(
            reconnect_policy, ReconnectPolicy
        ):
            raise TypeError("reconnect_policy must be a ReconnectPolicy or None")
        self.reconnect_policy = reconnect_policy or ReconnectPolicy()
        self._proxy = normalize_proxy(proxy)
        if self._proxy is not None:
            parse_mqtt_proxy(self._proxy)
        self._account_transport: AccountTransport | None = current_account_transport()
        self._resolved_proxy: str | None = self._proxy
        self._connection_tracker = ConnectionStateTracker(on_connection_state)
        self._run_lock = threading.Lock()
        self._fatal_reason: str | None = None
        self._connected_since: float | None = None
        self._sequence_lock = threading.Lock()
        self._sequence_generation = 0
        self._queue_lookup_thread: int | None = None
        self._sequence_error: str | None = None
        self._recent_messages: OrderedDict[tuple[str, str], float] = OrderedDict()

    @property
    def connection_state(self) -> str:  # Lấy tên trạng thái kết nối hiện tại.
        return str(self._connection_tracker.snapshot()["state"])

    @property
    def connection_status(self) -> dict[str, Any]:  # Đọc trạng thái và lần thử lại.
        return self._connection_tracker.snapshot()

    def set_connection_state_callback(
        self, callback: ConnectionCallback | None
    ) -> None:  # Đổi callback theo dõi kết nối.
        self._connection_tracker.set_callback(callback)

    def _active_transport(self) -> AccountTransport | None:  # Chọn transport hiện tại.
        return current_account_transport() or self._account_transport

    def _prepare_mqtt_transport(self) -> str | None:  # Kiểm tra proxy và quyền kết nối.
        transport = self._active_transport()
        effective_proxy = resolve_account_proxy(self._proxy, transport=transport)
        if transport is not None:
            transport._admit_mqtt_connect(self.dataFB)
        if effective_proxy is not None:
            parse_mqtt_proxy(effective_proxy)
        self._resolved_proxy = effective_proxy
        return effective_proxy

    def _is_current_client(self, client: mqtt.Client) -> bool:  # Bỏ qua client cũ.
        with self._receive_lock:
            if self.mqtt is not None:
                return self.mqtt is client
            # Allow standalone callbacks before startup, but ignore a retired
            # client during reconnect backoff and after the listener stops.
            return not self._run_lock.locked() and not self._stop_event.is_set()

    def _accepts_message(
        self, client: mqtt.Client
    ) -> bool:  # Bỏ tin từ client cũ hoặc đã dừng.
        return not self._stop_event.is_set() and self._is_current_client(client)

    def _remember_message(
        self, body: dict[str, Any]
    ) -> bool:  # Lọc trùng theo ID tin và hội thoại.
        """Gọi khi giữ _receive_lock để ghi nhận và chuyển tin trong cùng phiên."""
        message_id = body.get("messageID")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 1024:
            return True
        thread_id = str(body.get("replyToID", ""))
        if len(thread_id) > 1024:
            return True
        key = (thread_id, message_id)
        now = time.monotonic()
        while self._recent_messages:
            first = next(iter(self._recent_messages))
            if now - self._recent_messages[first] < _MESSAGE_DEDUPE_TTL_SECONDS:
                break
            self._recent_messages.popitem(last=False)
        if key in self._recent_messages:
            return False
        self._recent_messages[key] = now
        while len(self._recent_messages) > _MESSAGE_DEDUPE_MAXSIZE:
            self._recent_messages.popitem(last=False)
        return True

    def _stop_receiving(
        self, *, only_if_idle: bool = False, owner: threading.Event | None = None
    ) -> mqtt.Client | None:  # Dừng nhận và đánh thức các bên chờ tin.
        with self._receive_lock:
            # Cancellation cleanup may run after a new listener has started.
            if owner is not None and not owner.is_set():
                return None
            if only_if_idle and (self._run_lock.locked() or self._pending_starts):
                return None
            self._stop_event.set()
            # Invalidate scheduled wake-ups and starts queued before this stop.
            self._receive_generation += 1
            for cancelled in self._pending_starts:
                cancelled.set()
            client = self.mqtt
        self._wake_message_waiters()
        return client

    def _publish_body_results(
        self, body: dict[str, Any]
    ) -> None:  # Xếp tin mới và đếm tin cũ bị loại.
        self.bodyResults = body
        if self.messageQueue.put_latest(body):
            with self._receive_lock:
                self.droppedMessages += 1
                dropped = self.droppedMessages
            _safe_print(
                f"[{datetime.datetime.now()}] Hàng đợi đầy "
                f"(max={self.messageQueueMaxSize}); đã bỏ tin cũ nhất; "
                f"tổng số tin bị bỏ={dropped}"
            )

    @staticmethod
    def _coerce_seq_id(
        value: Any, source: str = "seq_id"
    ) -> int | None:  # Chỉ nhận số thứ tự đồng bộ không âm.
        try:
            seq_id = int(str(value).strip())
        except (TypeError, ValueError):
            _safe_print(f"[{datetime.datetime.now()}] Bỏ qua {source} không hợp lệ.")
            return None
        if seq_id < 0:
            _safe_print(f"[{datetime.datetime.now()}] Bỏ qua {source} âm.")
            return None
        return seq_id

    def _set_last_seq_id(
        self, value: Any, source: str = "seq_id", *, sync_token: str | None = None
    ) -> bool:  # Cập nhật mốc và token nếu số thứ tự không lùi.
        seq_id = self._coerce_seq_id(value, source)
        if seq_id is None:
            return False
        with self._sequence_lock:
            if self.lastSeqID is None or seq_id >= self.lastSeqID:
                self._sequence_generation += 1
                self.lastSeqID = seq_id
                if sync_token is not None:
                    self.syncToken = sync_token
                    self.retry_count = 0
                return True
        _safe_print(f"[{datetime.datetime.now()}] Bỏ qua {source} cũ.")
        return False

    def _begin_sequence_lookup(self) -> int | None:  # Giới hạn lượt tra mốc đồng bộ.
        with self._sequence_lock:
            # The MQTT worker owns the refresh until it snapshots the outcome.
            if self._queue_lookup_thread is None:
                self._sequence_generation += 1
            elif self._queue_lookup_thread != threading.get_ident():
                return None
            return self._sequence_generation

    def _apply_thread_data(
        self, generation: int, result: dict[str, Any]
    ) -> int | None:  # Chỉ áp dụng kết quả tra cứu còn hiệu lực.
        seq_id = self._coerce_seq_id(
            result.get("last_seq_id"), "GraphQL sync_sequence_id"
        )
        if seq_id is None:
            raise ValueError("sync_sequence_id không hợp lệ.")
        with self._sequence_lock:
            if generation == self._sequence_generation:
                self.lastSeqID = seq_id
                self.fbt = result
                self._sequence_error = None
            return self.lastSeqID

    def _sequence_failed(
        self, generation: int, error: Exception
    ) -> int | None:  # Ghi lỗi tra cứu và giữ mốc đồng bộ hiện có.
        reason = classify_connection_error(error)
        with self._sequence_lock:
            if generation != self._sequence_generation:
                return self.lastSeqID
            self._sequence_error = reason
            seq_id = self.lastSeqID
        _safe_print(
            f"[{datetime.datetime.now()}] Không thể làm mới last_seq_id ({reason})."
        )
        return seq_id

    def get_last_seq_id_blocking(self) -> int | None:  # Tra mốc qua GraphQL đồng bộ.
        generation = self._begin_sequence_lookup()
        if generation is None:
            return self.lastSeqID
        try:
            result = _all_thread_data.func_blocking(self.dataFB)
            return self._apply_thread_data(generation, result)
        except Exception as error:
            return self._sequence_failed(generation, error)

    async def get_last_seq_id(self) -> int | None:  # Tra mốc qua GraphQL bất đồng bộ.
        generation = self._begin_sequence_lookup()
        if generation is None:
            return self.lastSeqID
        try:
            result = await _all_thread_data.func(self.dataFB)
            return self._apply_thread_data(generation, result)
        except Exception as error:
            return self._sequence_failed(generation, error)

    def _mark_fatal(self, reason: str) -> None:  # Ghi nhận lỗi buộc listener phải dừng.
        if self._fatal_reason is not None:
            return
        self._fatal_reason = reason
        if reason == "auth_required":
            transport = self._active_transport()
            if transport is not None:
                transport._require_auth()
        self._connection_tracker.update(
            "auth_required" if reason == "auth_required" else "fatal", reason
        )

    def _queue_cursor(
        self, client: mqtt.Client
    ) -> tuple[int, str | None] | None:  # Lấy mốc đồng bộ và token, tra lại khi thiếu.
        """Chụp cặp sequence và token, chỉ cho phép một lượt làm mới tại một thời điểm."""
        with self._sequence_lock:
            if self.syncToken is not None and self.lastSeqID is not None:
                return self.lastSeqID, self.syncToken
            if self._queue_lookup_thread is not None:
                return None
            self._queue_lookup_thread = threading.get_ident()
            self._sequence_generation += 1
            self._sequence_error = None
            self.syncToken = None
        try:
            self.get_last_seq_id_blocking()
        finally:
            with self._sequence_lock:
                seq_id, error = self.lastSeqID, self._sequence_error
                self._queue_lookup_thread = None
        if seq_id is not None and error in (None, "network"):
            return seq_id, None
        reason = error or "unknown"
        if reason != "network":
            self._mark_fatal(reason)
        self._reconnect_requested.set()
        client.disconnect()
        return None

    def _publish_pending_queue(
        self, client: mqtt.Client
    ) -> bool:  # Gửi yêu cầu đồng bộ khi listener còn chạy.
        if self._stop_event.is_set() or self._fatal_reason is not None:
            return False
        cursor = self._queue_cursor(client)
        if cursor is None:
            return False
        seq_id, sync_token = cursor
        topic, queue = sync_request(self.dataFB["FacebookID"], seq_id, sync_token)
        # A disconnect or terminal error can race the blocking sequence request.
        if self._stop_event.is_set() or self._fatal_reason is not None:
            return False
        result = client.publish(topic, json_minimal(queue), qos=1, retain=False)
        status = getattr(result, "rc", mqtt.MQTT_ERR_SUCCESS)
        if isinstance(status, int) and status != mqtt.MQTT_ERR_SUCCESS:
            self._reconnect_requested.set()
            client.disconnect()
            return False
        return True

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: object,
        properties: object | None = None,
    ) -> None:  # Kiểm tra mã kết nối trước khi đồng bộ.
        if not self._is_current_client(client):
            return
        if self._stop_event.is_set():
            client.disconnect()
            return
        rc = connack_rc(reason_code)
        if rc != 0:
            if rc in (4, 5):
                reason = "auth_required"
            elif rc == 3:
                reason = "network"
            else:
                reason = "protocol"
            if reason != "network":
                self._mark_fatal(reason)
            else:
                self._connection_tracker.update("reconnecting", reason)
            self._reconnect_requested.set()
            client.disconnect()
            return
        if self._publish_pending_queue(client) is not False:
            self._connected_since = time.monotonic()
            self._connection_tracker.update("connected")

    def _on_message(
        self, client: mqtt.Client, userdata: Any, msg: Any
    ) -> None:  # Lọc trùng, xếp tin và cập nhật mốc đồng bộ.
        if not self._accepts_message(client):
            return
        decoded = decode_sync_payload(msg.payload)
        if decoded is None:
            return
        payload, sync_token = decoded
        for delta in payload.get("deltas") or ():
            body = self._body_from_delta(delta)
            # Không giữ khóa khi đọc delta. Kiểm tra lại trước khi ghi vào
            # bộ nhớ chống trùng và queue vì disconnect có thể vừa hoàn tất.
            with self._receive_lock:
                if not self._accepts_message(client):
                    return
                if body is not None and self._remember_message(body):
                    self._publish_body_results(body)

        with self._receive_lock:
            if not self._accepts_message(client):
                return
            if sync_token is not None:
                self._set_last_seq_id(
                    payload.get("lastIssuedSeqId", payload["firstDeltaSeqId"]),
                    "MQTT first/last seq_id",
                    sync_token=sync_token,
                )
            elif "lastIssuedSeqId" in payload:
                self._set_last_seq_id(
                    payload["lastIssuedSeqId"], "MQTT lastIssuedSeqId"
                )

        if "errorCode" in payload:
            self._handle_queue_error(client, payload["errorCode"])

    def _handle_queue_error(
        self, client: mqtt.Client, error: object
    ) -> None:  # Thử đồng bộ lại khi hàng đợi bị tràn.
        is_overflow = error == 100 or str(error).upper() == "ERROR_QUEUE_OVERFLOW"
        with self._receive_lock:
            if not self._accepts_message(client):
                return
            retry = is_overflow and self.retry_count < self.max_retries
            if retry:
                with self._sequence_lock:
                    self.retry_count += 1
                    self.syncToken = None
        if retry:
            # Có thể cần gọi GraphQL để lấy sequence mới. Không giữ khóa khi chờ.
            self._publish_pending_queue(client)
            return

        reason = (
            "network"
            if is_overflow
            else classify_connection_error(RuntimeError(str(error)))
        )
        if reason != "network":
            self._mark_fatal(reason)
        _safe_print(f"MQTT queue thất bại ({reason}); chi tiết đã được ẩn.")
        self.retry_count = 0
        self._reconnect_requested.set()
        client.disconnect()

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: object,
        reason_code: object | None = None,
        properties: object | None = None,
    ) -> None:  # Báo trạng thái kết nối lại khi bị ngắt.
        if not self._is_current_client(client):
            return
        if not self._stop_event.is_set() and self._fatal_reason is None:
            self._connection_tracker.update("reconnecting", "network")

    def _build_client(self) -> mqtt.Client:  # Tạo client MQTT qua WebSocket có TLS.
        session_id = generate_session_id()
        user: dict[str, object] = {
            "u": self.dataFB["FacebookID"],
            "s": session_id,
            "chat_on": json_minimal(True),
            "fg": False,
            "d": generate_client_id(),
            "ct": "websocket",
            "aid": 219994525426954,
            "mqtt_sid": "",
            "cp": 3,
            "ecp": 10,
            "st": "/t_ms",
            "pm": [],
            "dc": "",
            "no_auto_fg": True,
            "gas": None,
            "pack": [],
        }
        host = f"wss://edge-chat.facebook.com/chat?region=eag&sid={session_id}"
        parsed_host = urlparse(host)
        client_options = mqtt_client_options()
        # One supervisor owns retry timing, even for legacy constructors.
        try:
            client = mqtt.Client(**client_options, reconnect_on_failure=False)
        except TypeError:
            client = mqtt.Client(**client_options)
            client._reconnect_on_failure = False
        client._connect_timeout = _CONNECT_TIMEOUT_SECONDS
        client.tls_set(cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        client.tls_insecure_set(False)
        effective_proxy = (
            self._resolved_proxy
            if self._resolved_proxy is not None
            else resolve_account_proxy(self._proxy, transport=self._active_transport())
        )
        if effective_proxy is not None:
            configure_mqtt_proxy(client, effective_proxy)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        client.username_pw_set(username=json_minimal(user))
        client.ws_set_options(
            path=f"{parsed_host.path}?{parsed_host.query}",
            headers={
                "Cookie": self.dataFB["cookieFacebook"],
                "Origin": "https://www.facebook.com",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/137 Safari/537.36",
                "Referer": "https://www.facebook.com/",
                "Host": "edge-chat.facebook.com",
            },
        )
        return client

    def connect_mqtt_blocking(self) -> None:  # Chạy listener MQTT trên luồng hiện tại.
        """Run one MQTT supervisor; startup and runtime share the retry policy."""
        self._run_listener()

    def _run_connection(self) -> str | None:  # Chạy một phiên MQTT rồi đóng client.
        """Chạy một client, đóng nó và trả về lý do kết thúc cho vòng retry."""
        self._reconnect_requested.clear()
        self._connected_since = None
        client: mqtt.Client | None = None
        try:
            self._prepare_mqtt_transport()
            client = self._build_client()
            with self._receive_lock:
                self.mqtt = client
            if self._stop_event.is_set():
                return None
            connect_result = client.connect(
                "edge-chat.facebook.com", port=443, keepalive=10
            )
            if (
                isinstance(connect_result, int)
                and connect_result != mqtt.MQTT_ERR_SUCCESS
            ):
                raise ConnectionFailure("network")
            if not self._stop_event.is_set():
                client.loop_forever(retry_first_connection=False)
            return self._fatal_reason or "network"
        except Exception as error:
            return self._fatal_reason or classify_connection_error(error)
        finally:
            if client is not None:
                try:
                    client.disconnect()
                except (OSError, ValueError):
                    _safe_print("MQTT cleanup failed (details hidden).")
            with self._receive_lock:
                if self.mqtt is client:
                    self.mqtt = None

    def _retry_delay(self, attempts: int) -> float:  # Tính thời gian chờ thử lại.
        if not self.reconnect_policy.allows(attempts):
            reason = (
                "retry_disabled"
                if not self.reconnect_policy.enabled
                else "retry_exhausted"
            )
            self._connection_tracker.update("fatal", reason, attempts)
            raise ConnectionFailure(reason)
        delay = self.reconnect_policy.delay(attempts)
        self._connection_tracker.update("reconnecting", "network", attempts, delay)
        return delay

    def _run_listener(
        self,
        cancelled: threading.Event | None = None,
        claimed: threading.Event | None = None,
    ) -> None:  # Giám sát một listener và thử lại khi lỗi mạng.
        with self._receive_lock:
            if cancelled is not None:
                self._pending_starts.discard(cancelled)
                if cancelled.is_set():
                    return
            if not self._run_lock.acquire(blocking=False):
                raise RuntimeError("MQTT listener is already running")
            if claimed is not None:
                claimed.set()
            self._stop_event.clear()
        attempts = 0
        try:
            self._fatal_reason = None
            with self._sequence_lock:
                self._sequence_generation += 1
                self._sequence_error = None
            if cancelled is not None and cancelled.is_set():
                self._stop_event.set()
                return
            self._connection_tracker.update("starting")
            while not self._stop_event.is_set():
                reason = self._run_connection()
                if reason is None or self._stop_event.is_set():
                    break
                if reason != "network":
                    self._mark_fatal(reason)
                    raise ConnectionFailure(reason) from None
                if (
                    self._connected_since is not None
                    and time.monotonic() - self._connected_since
                    >= self.reconnect_policy.stable_reset_after
                ):
                    attempts = 0
                attempts += 1
                delay = self._retry_delay(attempts)
                if self._stop_event.wait(delay):
                    break
        finally:
            self._stop_receiving()
            if self.connection_state not in {"fatal", "auth_required"}:
                self._connection_tracker.update("stopped", "stopped")
            with self._receive_lock:
                if claimed is not None:
                    claimed.clear()
                self._run_lock.release()

    async def connect_mqtt(self) -> None:  # Chạy MQTT ở luồng riêng, dọn dẹp khi hủy.
        """Run MQTT off-loop and reap its worker when the coroutine is cancelled."""
        cancelled = threading.Event()
        claimed = threading.Event()
        with self._receive_lock:
            self._pending_starts.add(cancelled)
        worker = asyncio.create_task(
            asyncio.to_thread(self._run_listener, cancelled, claimed)
        )
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            with self._receive_lock:
                cancelled.set()
                queued = cancelled in self._pending_starts
                self._pending_starts.discard(cancelled)
                owns_run = claimed.is_set()
            stop = partial(self._disconnect_client, claimed) if owns_run else None
            if queued and not owns_run:
                # A queued start cannot claim the listener after cancellation.
                # It may be behind a long-lived owner in the same executor.
                worker.cancel()
                self._stop_receiving(only_if_idle=True)
            await finish_listener_worker(worker, stop)
            raise
        finally:
            with self._receive_lock:
                self._pending_starts.discard(cancelled)

    def _disconnect_client(
        self, owner: threading.Event | None = None
    ) -> None:  # Dừng nhận tin rồi ngắt đúng client.
        client = self._stop_receiving(owner=owner)
        if client is not None:
            try:
                client.disconnect()
            except (OSError, ValueError):
                _safe_print("MQTT disconnect failed (details hidden).")

    def disconnect_blocking(self) -> None:  # Ngắt MQTT và giữ trạng thái lỗi nếu có.
        self._disconnect_client()
        if self.connection_state not in {"fatal", "auth_required"}:
            self._connection_tracker.update("stopped", "stopped")

    async def disconnect(self) -> None:  # Ngắt MQTT trên một luồng riêng.
        # The MQTT loop may already occupy the only default executor worker.
        await run_listener_worker(self.disconnect_blocking)
