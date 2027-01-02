"""
fbchat-v2 :: _listening_e2ee.py
================================

Lắng nghe tin nhắn Facebook Messenger có giải mã E2EE (Secret Conversations /
Labyrinth) bằng cách giao tiếp với binary Go `fbchat-bridge-e2ee` qua
stdin/stdout (line-delimited JSON-RPC).

Ưu điểm so với phiên bản ctypes/dll:
- Không cần thư mục `meta-messenger.js/` tồn tại trong workspace.
- Không cần load shared library bằng ctypes (an toàn hơn — bridge crash không
  kéo Python crash theo).
- Bridge có thể được phân phối dưới dạng .exe đơn lẻ.

Cách build binary (1 lần):
    cd fbchat-v2/bridge-e2ee
    git clone https://github.com/mautrix/meta.git ./meta
    go mod tidy
    go build -ldflags="-s -w" -o ../build/fbchat-bridge-e2ee.exe .

Override đường dẫn binary bằng env: FBCHAT_E2EE_BIN=/path/to/binary

Tại sao không pure Python?
--------------------------
Giải mã E2EE Messenger cần Signal Protocol (Curve25519, Double Ratchet, Sender
Keys, AES-GCM, HKDF, Noise XX) + giao thức nội bộ Meta (Labyrinth /
Lightspeed). Tổng cộng ~100k LOC Go đã được audit, không có lib Python tương
đương. Tự re-implement = rủi ro bảo mật cao + bảo trì không nổi khi Meta đổi
giao thức.

Author: MinhHuyDev
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import subprocess  # noqa: F401 - giữ module attribute cho test monkeypatch
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from queue import Empty
from typing import TYPE_CHECKING, Any, Optional

import httpx  # noqa: F401 - giữ module attribute cho test monkeypatch

from _core import __version__ as _PACKAGE_VERSION  # noqa: F401
from _core._console import safe_print as _safe_print
from _core._http import (
    current_account_transport,
    normalize_proxy,
    resolve_account_proxy,
)
from _core._metrics import BotMetrics
from _core._utils import parse_cookie_string
from _messaging import _bridge_binary
from _messaging._bridge_binary import (  # noqa: F401
    _BRIDGE_RELEASE_REPOSITORY,
    _MAX_BRIDGE_MANIFEST_SIZE,
    _MAX_BRIDGE_SIZE,
    _RELEASE_VERSION_PATTERN,
    _SOURCE_BRIDGE_EMBED_PATTERNS,
    _SOURCE_BRIDGE_MODULE_FILES,
    _TRUSTED_DOWNLOAD_HOSTS,
)
from _messaging._bridge_checksums import (  # noqa: F401
    BRIDGE_RELEASE_VERSION,
    BRIDGE_SHA256,
)
from _messaging._bridge_errors import (  # noqa: F401
    DELIVERY_STATUS_UNKNOWN,
    BridgeError,
    BridgeStartupError,
    _BRIDGE_PROTOCOL_VERSION,
    _BRIDGE_REQUIRED_CAPABILITIES,
    _BRIDGE_STATE_EVENT,
    _BridgeConnectionError,
    _FAILURE_CLASS_BY_CODE,
    _MESSAGE_SEND_METHODS,
    _SAFE_BRIDGE_FAILURE_CODES,
    _TERMINAL_CONNECTION_ERRORS,
    _bridge_failure_reason,
    _classify_bridge_connection_error,
    _safe_failure_code,
    _safe_fatal_reason,
    _terminal_event_reason,
)
from _messaging._bridge_event_queue import _BridgeEventQueue, _ready_flag
from _messaging._bridge_process import (  # noqa: F401
    _BridgeRPCProcess,
    _WriteRequest,
)
from _messaging._bridge_redaction import (  # noqa: F401
    _BRIDGE_REDACTED,
    _format_exception_chain,
    _is_sensitive_bridge_log_key,
    _is_valid_bridge_event,
    _redact_bridge_log_value,
    _redact_bridge_text,
    _redact_bridge_text_fallback,
)
from _messaging._bridge_watchdog import (  # noqa: F401
    _BridgeHealth,
    _BridgeProcess,
)
from _messaging._reconnect import (
    ConnectionStateTracker,
    ReconnectPolicy,
    finish_listener_worker,
    run_listener_worker,
)

if TYPE_CHECKING:
    from _core._transport import AccountTransport
    from _messaging._bridge_actions import BridgeActions

_THIS_MODULE = sys.modules[__name__]
_REQUIRED_COOKIES = ("c_user", "xs", "datr", "fr")


def _bridge_cookies(raw: str) -> dict[str, str]:  # Lọc cookie cần gửi cho bridge.
    """Validate the same cookie requirements for the CLI and the bridge."""
    cookies = parse_cookie_string(raw)
    missing = [name for name in _REQUIRED_COOKIES if not cookies.get(name)]
    if missing:
        raise ValueError(
            f"Thiếu cookie bắt buộc cho E2EE bridge: {', '.join(missing)}."
        )
    keep = {*_REQUIRED_COOKIES, "sb", "wd", "presence"}
    return {key: value for key, value in cookies.items() if key in keep}


# ---------------------------------------------------------------------------
# Binary discovery compatibility wrappers (ủy quyền cho _bridge_binary)
# ---------------------------------------------------------------------------


def _binary_name() -> str:  # Lấy tên tệp thực thi cho hệ điều hành hiện tại.
    return _bridge_binary.binary_name()


def _is_source_checkout() -> bool:  # Nhận diện listener chạy từ mã nguồn.
    return _bridge_binary.is_source_checkout(_ns=_THIS_MODULE)


def _expected_package_version() -> str:  # Lấy phiên bản gói ứng với bản đang chạy.
    return _bridge_binary.expected_package_version(_ns=_THIS_MODULE)


def _bridge_cache_path() -> Path:  # Tìm đường dẫn cache theo phiên bản gói.
    return _bridge_binary.bridge_cache_path(_ns=_THIS_MODULE)


def _default_binary_path() -> Path:  # Chọn đường dẫn mặc định trong build hoặc cache.
    return _bridge_binary.default_binary_path(_ns=_THIS_MODULE)


def _bridge_binary_for_use() -> tuple[Path, str]:  # Lấy đường dẫn và nguồn bridge.
    return _bridge_binary.bridge_binary_for_use(_ns=_THIS_MODULE)


def _source_bridge_inputs() -> list[Path]:  # Liệt kê các tệp đầu vào khi dựng bridge.
    return _bridge_binary.source_bridge_inputs(_ns=_THIS_MODULE)


def _source_bridge_is_stale(binary: Path) -> bool:  # Kiểm tra bridge cần dựng lại.
    return _bridge_binary.source_bridge_is_stale(binary, _ns=_THIS_MODULE)


def _normalize_bridge_digest(value: str) -> str:  # Chuẩn hóa mã băm SHA-256 của bridge.
    return _bridge_binary.normalize_bridge_digest(value)


def _release_version_and_digest(
    binary_name: str,
) -> tuple[str, str]:  # Lấy phiên bản và SHA-256 theo tên tệp phát hành.
    return _bridge_binary.release_version_and_digest(binary_name, _ns=_THIS_MODULE)


def _validate_https_download_url(url: str) -> None:  # Kiểm tra miền và HTTPS khi tải.
    _bridge_binary.validate_https_download_url(url)


def _sha256_file(path: Path) -> str:  # Tính SHA-256 theo từng khối dữ liệu.
    return _bridge_binary.sha256_file(path)


def _platform_bridge_asset() -> tuple[str, str]:  # Chọn tệp bridge cho máy hiện tại.
    return _bridge_binary.platform_bridge_asset()


def _verify_bridge_checksum(
    path: Path, *, explicit_binary: bool = False
) -> None:  # Đối chiếu SHA-256 với mã băm tin cậy.
    _bridge_binary.verify_bridge_checksum(
        path, explicit_binary=explicit_binary, _ns=_THIS_MODULE
    )


def _verify_managed_binary(path: Path) -> None:  # Xác minh và cấp quyền chạy nếu cần.
    _bridge_binary.verify_managed_binary(path, _ns=_THIS_MODULE)


def _release_asset(
    assets: object, release_tag: str, name: str
) -> tuple[str, str | None]:  # Lấy URL và mã băm nếu có cho tệp đã chọn.
    return _bridge_binary.release_asset(assets, release_tag, name, _ns=_THIS_MODULE)


def _verify_release_manifest(
    url: str, binary_name: str, expected_sha256: str
) -> None:  # Kiểm tra mã băm của bridge trong SHA256SUMS.
    _bridge_binary.verify_release_manifest(
        url, binary_name, expected_sha256, _ns=_THIS_MODULE
    )


def _download_bridge(
    target_path: Path, *, verify_manifest: bool = False
) -> None:  # Tải và xác minh bridge trước khi thay tệp cũ.
    _bridge_binary.download_bridge(
        target_path, verify_manifest=verify_manifest, _ns=_THIS_MODULE
    )


def _resolve_binary() -> Path:  # Tìm hoặc tải bản bridge phù hợp cho listener.
    return _bridge_binary.resolve_binary(_ns=_THIS_MODULE)


# ---------------------------------------------------------------------------
# Public listener — API tương thích với _listening.py
# ---------------------------------------------------------------------------


class listeningE2EEEvent:
    """Lắng nghe tin nhắn (regular + E2EE).

    Tương thích với `listeningEvent` của _listening.py:
        l = listeningE2EEEvent(dataFB)
        await l.connect_mqtt()        # async; cleanup đầy đủ khi task bị hủy
        # hoặc l.connect_mqtt_blocking() trong worker thread riêng

    Bổ sung:
        @l.on_message
        def handler(evt: dict): ...

        l.send_e2ee_message(chat_jid, "pong",
                            reply_to_id=..., reply_to_sender_jid=...)
    """

    _RECENT_MESSAGE_TTL = 10 * 60.0
    _MAX_RECENT_MESSAGE_KEYS = 2048
    _proxy: str | None = None
    _metrics: BotMetrics | None = None
    _send_permitted: Callable[[], bool] | None = None

    def __init__(
        self,
        dataFB: dict,
        *,
        log_level: str = "none",
        device_path: Optional[str] = None,
        e2ee_memory_only: bool = True,
        enable_e2ee: bool = True,
        binary_path: Optional[str] = None,
        debug_errors: bool = False,
        reconnect_policy: ReconnectPolicy | None = None,
        on_connection_state: Callable[[dict[str, Any]], None] | None = None,
        proxy: str | None = None,
        metrics: BotMetrics | None = None,
    ) -> None:  # Chuẩn bị cấu hình và trạng thái của listener.
        self.dataFB = dataFB
        self.log_level = log_level
        self.device_path = device_path
        self.e2ee_memory_only = e2ee_memory_only
        self.enable_e2ee = enable_e2ee
        self.debug_errors = debug_errors
        self._binary_path_override = binary_path
        self._proxy = normalize_proxy(proxy)
        self._account_transport: AccountTransport | None = current_account_transport()
        self._metrics = metrics
        if reconnect_policy is not None and not isinstance(
            reconnect_policy, ReconnectPolicy
        ):
            raise TypeError("reconnect_policy must be ReconnectPolicy or None")
        self.reconnect_policy = reconnect_policy or ReconnectPolicy()

        self._on_message: Callable[[dict[str, Any]], None] | None = None
        self._bridge: Optional[_BridgeProcess] = None
        self._lifecycle_lock = threading.Lock()
        self._readiness = threading.Condition(self._lifecycle_lock)
        self._run_started = False
        self._stop = threading.Event()
        self._startup_done = threading.Event()
        self._connected = threading.Event()
        self._e2ee_connected = threading.Event()
        self._startup_error: BaseException | None = None
        self._terminal_reason: str | None = None
        self._connection_tracker = ConnectionStateTracker(on_connection_state)
        # Chỉ bản upsert tạm cần giữ thêm dấu băm nội dung để so với insert.
        self._recent_message_keys: OrderedDict[bytes, tuple[float, bytes | None]] = (
            OrderedDict()
        )

        self.bodyResults = self._fresh_body()
        self.e2eeBodyResults: dict[str, Any] = {"chatJid": None, "senderJid": None}

        # Compat fields. Do not fetch the full inbox/thread list here: it can
        # block bridge startup for a long time and is not needed by the E2EE RPC listener.
        self.fbt: dict[str, Any] = {}
        self.lastSeqID = None
        self.syncToken = None

    # ------------------------------------------------------------------
    @staticmethod
    def _fresh_body() -> dict[str, Any]:  # Tạo bộ trường trống cho từng tin nhắn.
        return {
            "body": None,
            "timestamp": 0,
            "userID": 0,
            "messageID": None,
            "replyToID": 0,
            "type": None,
            "attachments": {"id": 0, "url": None},
            "mentions": [],
        }

    def on_message(
        self, fn: Callable[[dict[str, Any]], None]
    ) -> Callable[[dict[str, Any]], None]:  # Đăng ký callback nhận sự kiện công khai.
        self._on_message = fn
        return fn

    @property
    def connection_state(self) -> str:  # Trả về tên trạng thái kết nối hiện tại.
        return str(self.connection_status["state"])

    @property
    def connection_status(self) -> dict[str, Any]:  # Ưu tiên lỗi dừng khi báo kết nối.
        status = self._connection_tracker.snapshot()
        reason = self._terminal_reason
        if reason is not None and not self._stop.is_set():
            status.update(
                state="auth_required" if reason == "auth_required" else "fatal",
                reason=reason,
                attempt=0,
                next_retry_in=0.0,
            )
        return status

    def set_connection_state_callback(
        self, callback: Callable[[dict[str, Any]], None] | None
    ) -> None:  # Đặt hoặc gỡ callback theo dõi kết nối.
        self._connection_tracker.set_callback(callback)

    def _update_connection_state(
        self,
        state: str,
        reason: str = "",
        attempt: int = 0,
        next_retry_in: float = 0.0,
    ) -> None:  # Đồng bộ trạng thái và số liệu kết nối.
        if (
            self._terminal_reason is not None
            and state != "stopped"
            and reason != self._terminal_reason
        ):
            return
        self._connection_tracker.update(
            state,
            reason=reason,
            attempt=attempt,
            next_retry_in=next_retry_in,
        )
        if self._metrics is not None:
            status = self.connection_status
            self._metrics._connection_changed(status["state"], status["attempt"])
            # Hook có thể đã nhường luồng đúng lúc stop hoặc lỗi terminal.
            # Không để lần ghi cũ làm MessengerBot.ready bật lại.
            if self._terminal_reason is not None or self._stop.is_set():
                current = self.connection_status
                if current != status:
                    self._metrics._connection_changed(
                        current["state"], current["attempt"]
                    )

    def get_last_seq_id(self):  # Cập nhật số thứ tự cuối từ dữ liệu đã lưu.
        self.lastSeqID = self.fbt.get("last_seq_id")
        _safe_print(f"[{datetime.datetime.now()}] last_seq_id đã được cập nhật")
        return self.lastSeqID

    @property
    def startup_timeout(self) -> float:  # Tính hạn khởi động theo cấu hình E2EE.
        """Safety ceiling for callers; each bridge phase still owns its timeout."""
        return _BridgeProcess.startup_timeout(enable_e2ee=self.enable_e2ee)

    def wait_until_connected(
        self, timeout: float = 60.0, *, require_e2ee: bool = False
    ) -> bool:  # Chờ các kênh sẵn sàng hoặc báo lỗi khởi động.
        """Đợi listener handshake xong trước khi gửi/đọc event.

        Trả False khi hết hạn hoặc listener dừng. Nếu bước khởi động đã
        báo lỗi, giữ nguyên ngoại lệ để caller biết nguyên nhân.
        """
        if timeout < 0:
            raise ValueError("timeout must not be negative")
        deadline = time.monotonic() + timeout
        need_e2ee = require_e2ee and self.enable_e2ee
        with self._readiness:
            while True:
                if self._startup_error is not None:
                    raise self._startup_error
                if self._stop.is_set():
                    return False
                # Reader có thể báo mất kết nối trước khi RPC khởi động trả lỗi.
                if self._startup_done.is_set():
                    if self._terminal_reason is not None:
                        return False
                    if self._connected.is_set() and (
                        not need_e2ee or self._e2ee_connected.is_set()
                    ):
                        return True
                remaining = max(0.0, deadline - time.monotonic())
                if not remaining:
                    return False
                self._readiness.wait(remaining)

    # ------------------------------------------------------------------
    def _build_cookie_dict(self) -> dict[str, str]:  # Chọn cookie cho phiên bridge.
        return _bridge_cookies(self.dataFB["cookieFacebook"])

    # ------------------------------------------------------------------
    def _claim_run(
        self,
        *,
        cancelled: threading.Event | None = None,
        claimed: threading.Event | None = None,
    ) -> None:  # Chỉ cho phép khởi động listener một lần.
        """Claim this single-use listener before mutating lifecycle state."""
        with self._lifecycle_lock:
            if cancelled is not None and cancelled.is_set():
                raise BridgeError("listener start was cancelled")
            if self._run_started or self._stop.is_set():
                raise RuntimeError(
                    "E2EE listener instances are single-use; create a new instance."
                )
            self._run_started = True
            self._startup_error = None
            self._startup_done.clear()
            self._connected.clear()
            self._e2ee_connected.clear()
        self._update_connection_state("starting")
        cancelled_during_claim = False
        with self._readiness:
            if cancelled is not None and cancelled.is_set():
                self._stop.set()
                self._startup_done.set()
                self._readiness.notify_all()
                cancelled_during_claim = True
            elif claimed is not None:
                claimed.set()
        if cancelled_during_claim:
            self._update_connection_state("stopped", reason="stopped")
            raise BridgeError("listener start was cancelled")

    def _on_startup_retry(
        self, reason: str, attempt: int, delay: float
    ) -> None:  # Xóa cờ sẵn sàng và báo lịch thử kết nối lại.
        self._set_ready_flags(regular=False, e2ee=False)
        self._update_connection_state(
            "reconnecting",
            reason=reason,
            attempt=attempt,
            next_retry_in=delay,
        )

    def _latch_terminal(self, reason: str) -> None:  # Ghi lỗi và báo các luồng chờ.
        # Reader hoặc watchdog chỉ xóa readiness và báo trạng thái ngay.
        # Callback của ứng dụng vẫn chạy trong poll loop.
        with self._readiness:
            if self._stop.is_set():
                return
            self._terminal_reason = reason
            self._connected.clear()
            self._e2ee_connected.clear()
            self._readiness.notify_all()
            if self._metrics is not None:
                self._metrics._connection_changed(self.connection_state)

    def _set_ready_flags(
        self, *, regular: bool | None = None, e2ee: bool | None = None
    ) -> bool:  # Cập nhật cờ sẵn sàng của từng kênh kết nối.
        with self._readiness:
            if self._stop.is_set() or self._terminal_reason is not None:
                return False
            for flag, value in (
                (self._connected, regular),
                (self._e2ee_connected, e2ee),
            ):
                if value is True:
                    flag.set()
                elif value is False:
                    flag.clear()
            self._readiness.notify_all()
            return True

    def connect_mqtt_blocking(
        self,
        *,
        _cancelled: threading.Event | None = None,
        _claimed: threading.Event | None = None,
    ) -> None:  # Mở bridge và nhận sự kiện trên luồng hiện tại.
        """Khởi động bridge subprocess + connect Messenger (blocking poll loop).

        Startup fail closed nếu protocol/version hoặc transport E2EE không sẵn
        sàng. Sau đó watchdog tự động respawn khi subprocess crash/treo/mất kết
        nối theo reconnect policy; native socket reconnect tiếp tục chạy trong
        Go bridge mà không respawn process còn khỏe.
        """
        self._claim_run(cancelled=_cancelled, claimed=_claimed)
        bridge: _BridgeProcess | None = None
        try:
            transport = current_account_transport() or self._account_transport
            effective_proxy = resolve_account_proxy(self._proxy, transport=transport)
            binary = (
                Path(self._binary_path_override)
                if self._binary_path_override
                else _resolve_binary()
            )
            bridge = _BridgeProcess(
                binary,
                log_stderr=self.debug_errors,
                reconnect_policy=self.reconnect_policy,
            )
            if (
                transport is not None
                and hasattr(bridge, "_account_transport")
                and bridge._account_transport is None
            ):
                bridge._account_transport = transport
            bridge._metrics = self._metrics
            bridge._send_permitted = self._send_permitted
            bridge._on_terminal = self._latch_terminal
            with self._lifecycle_lock:
                if self._stop.is_set():
                    raise BridgeError("listener stopped during bridge startup")
                self._bridge = bridge

            cfg: dict[str, Any] = {
                "cookies": self._build_cookie_dict(),
                "platform": "facebook",
                "logLevel": self.log_level,
                "e2eeMemoryOnly": self.e2ee_memory_only,
            }
            if self.device_path:
                cfg["devicePath"] = self.device_path
            if effective_proxy is not None:
                cfg["proxy"] = effective_proxy

            bridge.connect_client(
                cfg,
                enable_e2ee=self.enable_e2ee,
                reconnect_policy=self.reconnect_policy,
                on_retry=self._on_startup_retry,
            )
            # Khởi động watchdog — auto-respawn khi bridge crash
            bridge.start_watchdog(connect_cfg=cfg, enable_e2ee=self.enable_e2ee)
            with self._readiness:
                if self._bridge is not bridge or self._stop.is_set():
                    raise BridgeError("listener stopped during bridge startup")
                if self._terminal_reason is None:
                    self._connected.set()
                    if self.enable_e2ee:
                        self._e2ee_connected.set()
                self._startup_done.set()
                self._readiness.notify_all()
            if self._terminal_reason is None:
                self._update_connection_state("connected")
                _safe_print(f"[{datetime.datetime.now()}] Bridge login succeeded")
                if self.enable_e2ee:
                    _safe_print(f"[{datetime.datetime.now()}] E2EE connected")

            self._poll_loop(bridge)
        except BaseException as exc:
            with self._readiness:
                self._startup_error = exc
                self._connected.clear()
                self._e2ee_connected.clear()
                self._startup_done.set()
                self._readiness.notify_all()
            if not self._stop.is_set():
                reason = self._terminal_reason or _classify_bridge_connection_error(exc)
                self._update_connection_state(
                    "auth_required" if reason == "auth_required" else "fatal",
                    reason=reason,
                )
            self._stop_listener(preserve_state=True)
            if bridge is not None:
                bridge.close()
            raise

    async def connect_mqtt(self) -> None:  # Chạy listener và chờ dừng nếu bị hủy.
        """Chạy poll loop ngoài event loop và join worker khi bị hủy.

        Bridge/RPC I/O có timeout riêng; cancellation đợi worker thoát thay vì
        trả về sớm rồi để một listener mồ côi tiếp tục chạy nền.
        """
        cancelled = threading.Event()
        claimed = threading.Event()
        worker = run_listener_worker(
            lambda: self.connect_mqtt_blocking(_cancelled=cancelled, _claimed=claimed)
        )
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled.set()
            with self._lifecycle_lock:
                owns_listener = claimed.is_set()
            await finish_listener_worker(worker, self.stop if owns_listener else None)
            raise

    def stop(self) -> None:  # Dừng listener và chuyển sang trạng thái stopped.
        self._stop_listener(preserve_state=False)

    def _stop_listener(self, *, preserve_state: bool) -> None:  # Báo dừng, đóng bridge.
        with self._readiness:
            self._stop.set()
            self._startup_done.set()
            self._connected.clear()
            self._e2ee_connected.clear()
            bridge = self._bridge
            self._bridge = None
            self._readiness.notify_all()
        if not preserve_state:
            self._update_connection_state("stopped", reason="stopped")
        if bridge is not None:
            bridge.close()

    # ------------------------------------------------------------------
    def _apply_bridge_state(
        self, state: dict[str, Any], *, generation_recovering: bool
    ) -> bool:  # Đồng bộ hai kênh theo trạng thái phục hồi bridge.
        """Áp dụng trạng thái nội bộ và trả về cờ chờ handshake của bridge."""
        marker = state.get("generationRecovering")
        if isinstance(marker, bool):
            generation_recovering = marker
        elif generation_recovering:
            # Probe cũ không thể xác nhận handshake của generation mới.
            return True

        if not self._set_ready_flags(
            regular=_ready_flag(state.get("connected")),
            e2ee=_ready_flag(state.get("e2eeConnected")),
        ):
            return generation_recovering
        if self._connected.is_set() and (
            not self.enable_e2ee or self._e2ee_connected.is_set()
        ):
            if self.connection_state != "connected":
                self._update_connection_state("connected")
            return False

        reason = state.get("reason")
        if reason == "auth_required":
            status = "auth_required"
        elif reason in {"configuration", "protocol", "unknown"}:
            status = "fatal"
        else:
            status = "reconnecting"
            reason = "network"
        attempt = state.get("attempt")
        next_retry = state.get("nextRetryIn")
        self._update_connection_state(
            status,
            reason=reason,
            attempt=attempt if type(attempt) is int and attempt >= 0 else 0,
            next_retry_in=(
                float(next_retry)
                if isinstance(next_retry, (int, float))
                and not isinstance(next_retry, bool)
                and next_retry >= 0
                else 0.0
            ),
        )
        return generation_recovering

    def _handle_bridge_fatal(self, evt: dict[str, Any]) -> None:  # Báo lỗi dừng bridge.
        self._set_ready_flags(regular=False, e2ee=False)
        reason = _safe_fatal_reason(evt.get("reason"))
        self._update_connection_state(
            "auth_required" if reason == "auth_required" else "fatal",
            reason=reason,
        )
        if self._stop.is_set():
            return
        detail = (
            _redact_bridge_text(evt.get("error"))
            if self.debug_errors
            else "details hidden"
        )
        _safe_print(f"[{datetime.datetime.now()}] bridge_fatal: {detail}")
        if reason == "auth_required":
            raise BridgeError("bridge authentication is required")
        if reason == "device_state_lost":
            raise BridgeError("bridge memory-only device state was lost")
        if reason == "retry_exhausted":
            raise BridgeError("bridge watchdog exhausted its retry budget")
        raise BridgeError(f"bridge watchdog stopped ({reason})")

    def _apply_disconnect(
        self, evt: dict[str, Any]
    ) -> BridgeError | None:  # Quyết định thử lại hay báo lỗi sau khi mất kết nối.
        data = evt.get("data") or {}
        if data.get("isE2EE") is True:
            self._set_ready_flags(e2ee=False)
        else:
            self._set_ready_flags(regular=False)
        reason = _terminal_event_reason(evt, self.reconnect_policy)
        if reason is None:
            self._update_connection_state(
                "reconnecting",
                reason="network",
                attempt=1,
                next_retry_in=self.reconnect_policy.delay(1),
            )
            return None

        self._update_connection_state(
            "auth_required" if reason == "auth_required" else "fatal",
            reason=reason,
        )
        if reason in {"retry_disabled", "retry_exhausted"}:
            return BridgeError("bridge reconnect policy does not allow a retry")
        if reason == "auth_required":
            return BridgeError("bridge authentication is required")
        return BridgeError(f"bridge connection failed ({reason})")

    def _apply_connection_event(
        self, evt: dict[str, Any], *, generation_recovering: bool
    ) -> tuple[bool, BridgeError | None]:  # Cập nhật kết nối trước khi gọi callback.
        """Cập nhật hai kênh trước callback, giữ lỗi terminal cho sau callback."""
        event_type = evt.get("type")
        if event_type == "closed":
            self._set_ready_flags(regular=False, e2ee=False)
            self._update_connection_state("reconnecting", reason="network")
            return True, None
        if event_type == "disconnected":
            return generation_recovering, self._apply_disconnect(evt)
        if event_type in {"ready", "reconnected"}:
            if not generation_recovering and self._set_ready_flags(regular=True):
                if not self.enable_e2ee or self._e2ee_connected.is_set():
                    self._update_connection_state("connected")
        elif event_type == "e2eeConnected":
            if not generation_recovering and self._set_ready_flags(e2ee=True):
                if self._connected.is_set():
                    self._update_connection_state("connected")
        elif event_type == "potential_message_gap":
            self._update_connection_state(
                self.connection_state, reason="message_gap_possible"
            )
        return generation_recovering, None

    def _poll_loop(
        self, bridge: _BridgeProcess | None = None
    ) -> None:  # Đọc theo thứ tự và chuyển tiếp sự kiện công khai.
        """Đọc sự kiện theo FIFO, chỉ chuyển sự kiện công khai cho ứng dụng."""
        if bridge is None:
            with self._lifecycle_lock:
                bridge = self._bridge
        if bridge is None:
            raise BridgeError("bridge process is not available")

        read_event = (
            bridge.events.get_for_listener
            if isinstance(bridge.events, _BridgeEventQueue)
            else bridge.events.get
        )
        generation_recovering = False
        try:
            while not self._stop.is_set():
                try:
                    evt = read_event(timeout=1.0)
                except Empty:
                    continue

                if self._stop.is_set():
                    return
                event_type = evt.get("type")
                if event_type == _BRIDGE_STATE_EVENT:
                    generation_recovering = self._apply_bridge_state(
                        evt.get("data") or {},
                        generation_recovering=generation_recovering,
                    )
                    continue
                if event_type == "bridge_fatal":
                    self._handle_bridge_fatal(evt)
                    return

                generation_recovering, terminal_error = self._apply_connection_event(
                    evt, generation_recovering=generation_recovering
                )
                self._dispatch(evt)
                if terminal_error is not None:
                    raise terminal_error

        finally:
            self._stop_listener(
                preserve_state=self.connection_state in {"auth_required", "fatal"}
            )

    # ------------------------------------------------------------------
    def _dispatch(self, evt: dict[str, Any]) -> None:  # Lọc tin trùng rồi gọi callback.
        etype = evt.get("type")
        data = evt.get("data") or {}

        if etype in {"message", "e2eeMessage"}:
            if self._is_duplicate_message(data, regular=etype == "message"):
                return
            if self._metrics is not None:
                self._metrics._received_message()

        if etype == "message":
            self._populate_regular(data)
        elif etype == "e2eeMessage":
            self._populate_e2ee(data)
        elif etype == "ready":
            _safe_print(
                f"[{datetime.datetime.now()}] ready: "
                f"isNewSession={data.get('isNewSession')}"
            )
        elif etype == "e2eeConnected":
            _safe_print(f"[{datetime.datetime.now()}] e2eeConnected")
        elif etype == "disconnected":
            detail = f": {_redact_bridge_text(data)}" if self.debug_errors else ""
            _safe_print(f"[{datetime.datetime.now()}] disconnected{detail}")
        elif etype == "error":
            detail = (
                _redact_bridge_text(data) if self.debug_errors else "payload hidden"
            )
            _safe_print(f"[{datetime.datetime.now()}] bridge error ({detail})")

        if self._on_message:
            try:
                self._on_message(evt)
            except Exception as exc:  # noqa: BLE001
                detail = (
                    _redact_bridge_text(str(exc))
                    if self.debug_errors
                    else "details hidden"
                )
                _safe_print(
                    f"[{datetime.datetime.now()}] handler raised: "
                    f"{type(exc).__name__} ({detail})"
                )

    def _is_duplicate_message(
        self, data: dict[str, Any], *, regular: bool
    ) -> bool:  # Phân biệt tin trùng với bản bổ sung sau upsert.
        message_id = data.get("id")
        if not isinstance(message_id, (str, int)) or isinstance(message_id, bool):
            return False
        if isinstance(message_id, str) and not message_id:
            return False
        encoded = str(message_id).encode("utf-8", errors="strict")
        key = hashlib.sha256(encoded).digest()
        now = time.monotonic()
        cutoff = now - self._RECENT_MESSAGE_TTL
        while self._recent_message_keys:
            seen_at, _ = next(iter(self._recent_message_keys.values()))
            if seen_at >= cutoff:
                break
            self._recent_message_keys.popitem(last=False)
        previous = self._recent_message_keys.get(key)
        upsert = regular and data.get("isStandaloneUpsert") is True
        if previous is not None:
            first_seen, provisional = previous
            if provisional is None or upsert or not regular:
                return True
            # Chỉ insert đầu tiên có thể thay upsert, kể cả khi nội dung giống nhau.
            if provisional == self._message_content_digest(data):
                self._recent_message_keys[key] = (first_seen, None)
                return True
            self._recent_message_keys.move_to_end(key)
        digest = self._message_content_digest(data) if upsert else None
        self._recent_message_keys[key] = (now, digest)
        while len(self._recent_message_keys) > self._MAX_RECENT_MESSAGE_KEYS:
            self._recent_message_keys.popitem(last=False)
        return False

    @staticmethod
    def _message_content_digest(
        data: dict[str, Any],
    ) -> bytes:  # Băm nội dung và dữ liệu trả lời để so tin.
        # Insert có thể bổ sung ảnh hoặc tin được trả lời dù chữ giữ nguyên.
        content = (
            data.get("text") or "",
            data.get("attachments") or [],
            data.get("replyTo"),
        )
        digest = hashlib.sha256()
        for chunk in json.JSONEncoder(sort_keys=True).iterencode(content):
            digest.update(chunk.encode("utf-8"))
        return digest.digest()

    def _populate_regular(self, msg: dict[str, Any]) -> None:  # Nạp tin và xóa JID cũ.
        body = self._fresh_body()
        body["body"] = msg.get("text")
        body["timestamp"] = msg.get("timestampMs", 0)
        body["userID"] = msg.get("senderId", 0)
        body["messageID"] = msg.get("id")
        body["replyToID"] = msg.get("threadId", 0)
        body["type"] = "thread"
        body["mentions"] = msg.get("mentions", [])

        atts = msg.get("attachments") or []
        if atts:
            first = atts[0]
            body["attachments"]["id"] = (
                first.get("stickerId") or first.get("fileSize") or 0
            )
            body["attachments"]["url"] = first.get("url") or first.get("previewUrl")

        self.bodyResults = body
        self.e2eeBodyResults = {"chatJid": None, "senderJid": None}

    def _populate_e2ee(self, msg: dict[str, Any]) -> None:  # Nạp tin E2EE kèm các JID.
        body = self._fresh_body()
        body["body"] = msg.get("text")
        body["timestamp"] = msg.get("timestampMs", 0)
        body["userID"] = msg.get("senderId", 0)
        body["messageID"] = msg.get("id")
        body["replyToID"] = msg.get("threadId", 0)
        body["type"] = "e2ee"
        body["mentions"] = msg.get("mentions", [])

        atts = msg.get("attachments") or []
        if atts:
            first = atts[0]
            body["attachments"]["id"] = first.get("stickerId") or 0
            body["attachments"]["url"] = first.get("url") or first.get("previewUrl")

        self.bodyResults = body
        self.e2eeBodyResults = {
            "chatJid": msg.get("chatJid"),
            "senderJid": msg.get("senderJid"),
        }

    # ------------------------------------------------------------------
    # Helper sender APIs
    def _require_bridge(self) -> _BridgeProcess:  # Lấy bridge nếu listener chưa dừng.
        with self._lifecycle_lock:
            bridge = self._bridge
            stopped = self._stop.is_set()
        if bridge is None or stopped:
            raise RuntimeError("Chưa kết nối — gọi connect_mqtt() trước.")
        return bridge

    @property
    def actions(self) -> BridgeActions:  # Tạo bộ thao tác cho bridge của listener.
        """Trả về BridgeActions gắn với tiến trình bridge đang hoạt động."""
        from _messaging._bridge_actions import BridgeActions

        return BridgeActions(self._require_bridge())

    def send_message_blocking(
        self, thread_id: int, text: str, reply_to_id: str = ""
    ) -> dict[str, Any]:  # Gửi tin thường và chờ phản hồi từ bridge.
        bridge = self._require_bridge()
        opts: dict[str, Any] = {"threadId": thread_id, "text": text}
        if reply_to_id:
            opts["replyToId"] = reply_to_id
        return bridge.call_blocking("sendMessage", opts)

    async def send_message(
        self, thread_id: int, text: str, reply_to_id: str = ""
    ) -> dict[str, Any]:  # Gửi hoặc trả lời tin theo ID cuộc trò chuyện.
        bridge = self._require_bridge()
        opts: dict[str, Any] = {"threadId": thread_id, "text": text}
        if reply_to_id:
            opts["replyToId"] = reply_to_id
        return await bridge.call("sendMessage", opts)

    def send_e2ee_message_blocking(
        self,
        chat_jid: str,
        text: str,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:  # Gửi tin E2EE và chờ phản hồi từ bridge.
        bridge = self._require_bridge()
        return bridge.call_blocking(
            "sendE2EEMessage",
            {
                "chatJid": chat_jid,
                "text": text,
                "replyToId": reply_to_id,
                "replyToSenderJid": reply_to_sender_jid,
            },
        )

    async def send_e2ee_message(
        self,
        chat_jid: str,
        text: str,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:  # Gửi hoặc trả lời tin E2EE theo JID.
        bridge = self._require_bridge()
        return await bridge.call(
            "sendE2EEMessage",
            {
                "chatJid": chat_jid,
                "text": text,
                "replyToId": reply_to_id,
                "replyToSenderJid": reply_to_sender_jid,
            },
        )
