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
import json
import math
import queue
import ssl
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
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
from _messaging._mqtt_proxy import configure_mqtt_proxy, parse_mqtt_proxy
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

DEFAULT_MESSAGE_QUEUE_MAXSIZE = 1000
_CONNECT_TIMEOUT_SECONDS = 5.0
_MESSAGE_DEDUPE_TTL_SECONDS = 600.0
_MESSAGE_DEDUPE_MAXSIZE = 4096


def _validate_receive_timeout(timeout: float | None) -> None:
    if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
        raise ValueError("'timeout' must be a finite, non-negative number")


class _MessageQueue(queue.Queue[dict[str, Any]]):
    """Keep arrival times in lockstep with blocking reads and overflow drops."""

    def __init__(self, maxsize: int, notify: Callable[[], None]) -> None:
        super().__init__(maxsize)
        self._arrivals: deque[float] = deque()
        self._notify = notify

    def put(
        self, item: dict[str, Any], block: bool = True, timeout: float | None = None
    ) -> None:
        super().put(item, block=block, timeout=timeout)
        # Release the queue mutex before taking the listener's receive lock.
        self._notify()

    if sys.version_info >= (3, 13):

        def shutdown(self, immediate: bool = False) -> None:
            super().shutdown(immediate)
            self._notify()

    def put_latest(self, item: dict[str, Any]) -> bool:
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
    def _put(self, item: dict[str, Any]) -> None:
        self._arrivals.append(time.monotonic())
        super()._put(item)

    def _get(self) -> dict[str, Any]:
        self._arrivals.popleft()
        return super()._get()

    def get_if_ready(
        self, deadline: float | None, *, raise_on_shutdown: bool = False
    ) -> dict[str, Any] | None:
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


class listeningEvent:
    """Listener MQTT có queue giới hạn và API async không chặn event loop."""

    def __init__(
        self,
        dataFB: dict[str, Any],
        message_queue_maxsize: int = DEFAULT_MESSAGE_QUEUE_MAXSIZE,
        *,
        reconnect_policy: ReconnectPolicy | None = None,
        on_connection_state: ConnectionCallback | None = None,
        proxy: str | None = None,
    ) -> None:
        try:
            queue_size = int(message_queue_maxsize)
        except (TypeError, ValueError):
            queue_size = DEFAULT_MESSAGE_QUEUE_MAXSIZE
        if queue_size < 1:
            queue_size = DEFAULT_MESSAGE_QUEUE_MAXSIZE

        self.bodyResults = self._fresh_body_results()
        self.messageQueueMaxSize = queue_size
        self.messageQueue = _MessageQueue(queue_size, self._wake_message_waiters)
        # Khi phát tin, queue gọi lại _wake_message_waiters() ngay trên
        # luồng đang giữ khóa để kiểm tra phiên và cập nhật dữ liệu.
        self._receive_lock = threading.RLock()
        self._receive_ready = threading.Condition(self._receive_lock)
        self._receive_generation = 0
        self._receivers: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}
        self._pending_starts: set[threading.Event] = set()
        self.droppedMessages = 0
        self.syncToken: str | None = None
        self.lastSeqID: int | None = None
        self.dataFB = dataFB
        self.fbt: dict[str, Any] = {}
        self.retry_count = 0
        self.max_retries = 3
        self.mqtt: mqtt.Client | None = None
        self._stop_event = threading.Event()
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
    def connection_state(self) -> str:
        return str(self._connection_tracker.snapshot()["state"])

    @property
    def connection_status(self) -> dict[str, Any]:
        return self._connection_tracker.snapshot()

    def set_connection_state_callback(
        self, callback: ConnectionCallback | None
    ) -> None:
        self._connection_tracker.set_callback(callback)

    def _active_transport(self) -> AccountTransport | None:
        return current_account_transport() or self._account_transport

    def _prepare_mqtt_transport(self) -> str | None:
        transport = self._active_transport()
        effective_proxy = resolve_account_proxy(self._proxy, transport=transport)
        if transport is not None:
            transport._admit_mqtt_connect(self.dataFB)
        if effective_proxy is not None:
            parse_mqtt_proxy(effective_proxy)
        self._resolved_proxy = effective_proxy
        return effective_proxy

    def _is_current_client(self, client: mqtt.Client) -> bool:
        with self._receive_lock:
            if self.mqtt is not None:
                return self.mqtt is client
            # Allow standalone callbacks before startup, but ignore a retired
            # client during reconnect backoff and after the listener stops.
            return not self._run_lock.locked() and not self._stop_event.is_set()

    def _accepts_message(self, client: mqtt.Client) -> bool:
        return not self._stop_event.is_set() and self._is_current_client(client)

    def _remember_message(self, body: dict[str, Any]) -> bool:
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

    @staticmethod
    def _fresh_body_results() -> dict[str, Any]:
        return {
            "body": None,
            "timestamp": 0,
            "userID": 0,
            "messageID": None,
            "replyToID": 0,
            "type": None,
            "attachments": {"id": 0, "url": None},
        }

    def get_message_blocking(
        self, block: bool = False, timeout: float | None = None
    ) -> dict[str, Any] | None:
        """Chờ tối đa đến khi phiên hiện tại dừng, vẫn cho phép đọc tin có sẵn."""
        if block:
            _validate_receive_timeout(timeout)
        deadline = time.monotonic() + timeout if block and timeout is not None else None
        with self._receive_ready:
            generation = self._receive_generation
            while generation == self._receive_generation:
                body = self.messageQueue.get_if_ready(deadline, raise_on_shutdown=True)
                if body is not None or not block or self._stop_event.is_set():
                    return body
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._receive_ready.wait(remaining)
        return None

    async def get_message(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Chờ tin nhắn, trả None khi hết hạn hoặc đã ngắt kết nối và queue rỗng."""
        _validate_receive_timeout(timeout)
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else time.monotonic() + timeout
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
                remaining = None if deadline is None else deadline - time.monotonic()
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

    def _wake_message_waiters(self) -> None:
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

    def _stop_receiving(
        self, *, only_if_idle: bool = False, owner: threading.Event | None = None
    ) -> mqtt.Client | None:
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

    def _publish_body_results(self, body: dict[str, Any]) -> None:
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

    def _body_from_delta(self, delta: Any) -> dict[str, Any] | None:
        if not isinstance(delta, dict):
            return None
        metadata = delta.get("messageMetadata")
        if not isinstance(metadata, dict):
            return None

        thread_key = metadata.get("threadKey")
        if not isinstance(thread_key, dict):
            return None
        other_user_id = thread_key.get("otherUserFbId")
        body = self._fresh_body_results()
        body.update(
            {
                "body": delta.get("body"),
                "timestamp": metadata.get("timestamp", 0),
                "userID": metadata.get("actorFbId", 0),
                "messageID": metadata.get("messageId"),
                "replyToID": (
                    other_user_id
                    if other_user_id is not None
                    else thread_key.get("threadFbId", 0)
                ),
                "type": "user" if other_user_id is not None else "thread",
            }
        )
        attachments = delta.get("attachments")
        if (
            isinstance(attachments, list)
            and attachments
            and isinstance(attachments[0], dict)
        ):
            attachment = attachments[0]
            body["attachments"]["id"] = attachment.get("fbid", 0)
            mercury = attachment.get("mercury")
            blob = mercury.get("blob_attachment") if isinstance(mercury, dict) else None
            preview = blob.get("preview") if isinstance(blob, dict) else None
            if isinstance(preview, dict):
                body["attachments"]["url"] = preview.get("uri")
        return body

    @staticmethod
    def _coerce_seq_id(value: Any, source: str = "seq_id") -> int | None:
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
    ) -> bool:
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

    def _begin_sequence_lookup(self) -> int | None:
        with self._sequence_lock:
            # The MQTT worker owns the refresh until it snapshots the outcome.
            if self._queue_lookup_thread is None:
                self._sequence_generation += 1
            elif self._queue_lookup_thread != threading.get_ident():
                return None
            return self._sequence_generation

    def _apply_thread_data(self, generation: int, result: dict[str, Any]) -> int | None:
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

    def _sequence_failed(self, generation: int, error: Exception) -> int | None:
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

    def get_last_seq_id_blocking(self) -> int | None:
        generation = self._begin_sequence_lookup()
        if generation is None:
            return self.lastSeqID
        try:
            result = _all_thread_data.func_blocking(self.dataFB)
            return self._apply_thread_data(generation, result)
        except Exception as error:
            return self._sequence_failed(generation, error)

    async def get_last_seq_id(self) -> int | None:
        generation = self._begin_sequence_lookup()
        if generation is None:
            return self.lastSeqID
        try:
            result = await _all_thread_data.func(self.dataFB)
            return self._apply_thread_data(generation, result)
        except Exception as error:
            return self._sequence_failed(generation, error)

    def _mark_fatal(self, reason: str) -> None:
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

    def _publish_pending_queue(self, client: mqtt.Client) -> bool:
        if self._stop_event.is_set() or self._fatal_reason is not None:
            return False
        with self._sequence_lock:
            sync_token, seq_id = self.syncToken, self.lastSeqID
            if sync_token is None or seq_id is None:
                if self._queue_lookup_thread is not None:
                    return False
                self._queue_lookup_thread = threading.get_ident()
                self._sequence_generation += 1
                self._sequence_error = None
                self.syncToken = sync_token = None
        if sync_token is None:
            try:
                self.get_last_seq_id_blocking()
            finally:
                with self._sequence_lock:
                    seq_id, error = self.lastSeqID, self._sequence_error
                    self._queue_lookup_thread = None
            if seq_id is None or error not in (None, "network"):
                reason = error or "unknown"
                if reason != "network":
                    self._mark_fatal(reason)
                self._reconnect_requested.set()
                client.disconnect()
                return False

        queue: dict[str, Any] = {
            "sync_api_version": 10,
            "max_deltas_able_to_process": 1000,
            "delta_batch_size": 500,
            "encoding": "JSON",
            "entity_fbid": self.dataFB["FacebookID"],
            "orca_version": "1.2.0",
        }
        if sync_token is None:
            topic = "/messenger_sync_create_queue"
            queue["initial_titan_sequence_id"] = seq_id
            queue["device_params"] = None
        else:
            topic = "/messenger_sync_get_diffs"
            queue["last_seq_id"] = seq_id
            queue["sync_token"] = sync_token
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
    ) -> None:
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

    def _on_message(self, client: mqtt.Client, userdata: Any, msg: Any) -> None:
        if not self._accepts_message(client):
            return
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _safe_print("Không thể giải mã dữ liệu MQTT trên /t_ms.")
            return

        if not isinstance(payload, dict):
            _safe_print("Bỏ qua dữ liệu MQTT vì payload không phải JSON object.")
            return
        deltas = payload.get("deltas")
        if deltas is not None and not isinstance(deltas, list):
            _safe_print("Bỏ qua dữ liệu MQTT vì trường deltas không phải danh sách.")
            return
        sync_token: str | None = None
        if "syncToken" in payload and "firstDeltaSeqId" in payload:
            sync_token = payload.get("syncToken")
            if not isinstance(sync_token, str) or not sync_token:
                _safe_print("Bỏ qua dữ liệu MQTT vì syncToken không hợp lệ.")
                return

        for delta in deltas or []:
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

        if "errorCode" not in payload:
            return
        error = payload["errorCode"]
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
    ) -> None:
        if not self._is_current_client(client):
            return
        if not self._stop_event.is_set() and self._fatal_reason is None:
            self._connection_tracker.update("reconnecting", "network")

    def _build_client(self) -> mqtt.Client:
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

    def connect_mqtt_blocking(self) -> None:
        """Run one MQTT supervisor; startup and runtime share the retry policy."""
        self._run_listener()

    def _run_listener(
        self,
        cancelled: threading.Event | None = None,
        claimed: threading.Event | None = None,
    ) -> None:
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
                self._reconnect_requested.clear()
                self._connected_since = None
                client: mqtt.Client | None = None
                reason = "network"
                try:
                    self._prepare_mqtt_transport()
                    client = self._build_client()
                    with self._receive_lock:
                        self.mqtt = client
                    if self._stop_event.is_set():
                        break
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
                    reason = self._fatal_reason or "network"
                except Exception as error:
                    reason = self._fatal_reason or classify_connection_error(error)
                finally:
                    if client is not None:
                        try:
                            client.disconnect()
                        except (OSError, ValueError):
                            _safe_print("MQTT cleanup failed (details hidden).")
                    with self._receive_lock:
                        if self.mqtt is client:
                            self.mqtt = None
                if self._stop_event.is_set():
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
                if not self.reconnect_policy.allows(attempts):
                    reason = (
                        "retry_disabled"
                        if not self.reconnect_policy.enabled
                        else "retry_exhausted"
                    )
                    self._connection_tracker.update("fatal", reason, attempts)
                    raise ConnectionFailure(reason)
                delay = self.reconnect_policy.delay(attempts)
                self._connection_tracker.update(
                    "reconnecting", "network", attempts, delay
                )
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

    async def connect_mqtt(self) -> None:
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

    def _disconnect_client(self, owner: threading.Event | None = None) -> None:
        client = self._stop_receiving(owner=owner)
        if client is not None:
            try:
                client.disconnect()
            except (OSError, ValueError):
                _safe_print("MQTT disconnect failed (details hidden).")

    def disconnect_blocking(self) -> None:
        self._disconnect_client()
        if self.connection_state not in {"fatal", "auth_required"}:
            self._connection_tracker.update("stopped", "stopped")

    async def disconnect(self) -> None:
        # The MQTT loop may already occupy the only default executor worker.
        await run_listener_worker(self.disconnect_blocking)
