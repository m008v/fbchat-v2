"""
fbchat-v2 :: _send_e2ee.py
==========================

Gửi tin nhắn Facebook Messenger có **mã hoá đầu-cuối E2EE** (Secret
Conversations / Labyrinth) thông qua binary Go ``fbchat-bridge-e2ee``.

Module này dùng **chung** lớp ``_BridgeProcess`` và logic discovery binary
của ``_listening_e2ee.py`` — khuyến nghị **tái sử dụng bridge của listener**
thay vì spawn thêm process (mỗi process phải pair lại với Meta).

Hai chế độ dùng:

1. **Reuse** (khuyến nghị) — nhanh, không phải pair lại::

       from _messaging._listening_e2ee import listeningE2EEEvent
       from _messaging._send_e2ee import api as E2EESender

       listener = listeningE2EEEvent(dataFB)
       threading.Thread(target=listener.connect_mqtt_blocking, daemon=True).start()
       # ... đợi event "e2eeConnected" ...

       sender = E2EESender(listener=listener)
       sender.send(chat_jid="100012345678@msgr", contentSend="pong")
       sender.send_to_user("100012345678", "chủ động nhắn bằng Facebook ID")

2. **Standalone** - khởi động bridge riêng và chờ hai kênh sẵn sàng::

       async with E2EESender(dataFB=dataFB, log_level="warn") as sender:
           await sender.asend(chat_jid="100012345678", contentSend="hello")

API ``send(...)`` mô phỏng style của ``_send.py`` — trả về dict với
``{"success": 1, ...}``, ``{"uncertain": 1, ...}`` hoặc ``{"error": 1, ...}``.

Tham khảo: meta-messenger.js · ``Client.sendE2EEMessage()``.

Author: MinhHuyDev
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from _core._http import (
    current_account_transport,
    normalize_proxy,
    resolve_account_proxy,
)
from _core._traffic import TransportError
from _messaging._listening_e2ee import (
    BridgeError,
    DELIVERY_STATUS_UNKNOWN,
    _BridgeProcess,
    _bridge_cookies,
    _resolve_binary,
    listeningE2EEEvent,
)
from _messaging._reconnect import (
    ReconnectPolicy,
    finish_listener_worker,
    run_listener_worker,
)

if TYPE_CHECKING:
    from _core._transport import AccountTransport

E2EE_MESSENGER_SERVER = "msgr"
_logger = logging.getLogger(__name__)


@dataclass(slots=True, repr=False)
class _ConnectAttempt:
    enable_e2ee: bool
    bridge: _BridgeProcess | None = None
    info: dict[str, Any] = field(default_factory=dict)


def _resolve_device_path(
    device_path: str | None,
) -> str | None:  # Chuẩn hóa đường dẫn và tạo thư mục thiết bị.
    if not device_path:
        return None
    path = Path(device_path).expanduser()
    if not path.is_absolute():
        path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def normalize_chat_jid(
    target: str | int, *, default_server: str = E2EE_MESSENGER_SERVER
) -> str:  # Chuẩn hóa ID hoặc JID thành địa chỉ chat.
    """Chuẩn hoá Facebook user ID hoặc JID thành Messenger E2EE chat JID.

    Messenger E2EE events trả về ``chatJid`` dạng ``<facebook_id>@msgr``.
    Khi chủ động gửi, caller thường chỉ có Facebook numeric ID; helper này
    chuyển ``"100012345678"`` thành ``"100012345678@msgr"``. Nếu caller đã
    truyền JID đầy đủ như ``"100012345678@msgr"`` thì giữ nguyên.
    """
    target_str = str(target or "").strip()
    if not target_str:
        raise ValueError("Thiếu chat_jid hoặc Facebook user ID để gửi E2EE.")

    if target_str.lower().startswith(("fbid:", "facebook:")):
        target_str = target_str.split(":", 1)[1].strip()

    if "@" in target_str:
        return target_str

    if not target_str.isdigit():
        raise ValueError(
            "chat_jid phải là JID đầy đủ (`<id>@msgr`) hoặc Facebook numeric ID. "
            f"Giá trị nhận được: {target!r}"
        )

    server = (default_server or E2EE_MESSENGER_SERVER).strip().lstrip("@")
    return f"{target_str}@{server}"


def chat_jid_from_user_id(user_id: str | int) -> str:  # Đổi ID Facebook thành JID.
    """Alias rõ nghĩa cho ``normalize_chat_jid(user_id)``."""
    return normalize_chat_jid(user_id)


# ---------------------------------------------------------------------------
# Public sender
# ---------------------------------------------------------------------------


class api:
    """Sender E2EE — tương tự ``_send.api`` nhưng cho Secret Conversations.

    Khởi tạo:
        - ``api(listener=...)``  → reuse bridge của ``listeningE2EEEvent``
          (khuyến nghị; không tốn pairing).
        - ``api(dataFB=..., **opts)``  → spawn bridge riêng. Phải gọi
          ``connect()`` trước khi ``send()``.

    Ví dụ::

        sender = api(listener=listener)
        result = sender.send(
            chat_jid="100012345678",
            contentSend="pong",
            replyMessage="3EB0...",                      # tuỳ chọn
            replySenderJid="100087...@msgr",             # tuỳ chọn (nếu reply)
        )
        sender.send_to_user("100012345678", "chủ động nhắn")
        # → {"success": 1, "payload": {"messageID": "...", "timestamp": ...}}
        # hoặc {"error": 1, "payload": {"error-decription": "...", "error-code": "..."}}
    """

    # ------------------------------------------------------------------
    def __init__(
        self,
        listener: Optional[listeningE2EEEvent] = None,
        dataFB: Optional[dict] = None,
        *,
        log_level: str = "none",
        device_path: Optional[str] = None,
        e2ee_memory_only: bool = True,
        binary_path: Optional[str] = None,
        proxy: Optional[str] = None,
    ) -> None:  # Chọn dùng chung listener hoặc mở bridge riêng.

        if listener is None and dataFB is None:
            raise ValueError(
                "Phải truyền `listener=` (reuse) HOẶC `dataFB=` (standalone)."
            )
        if listener is not None and dataFB is not None:
            raise ValueError("Truyền `listener=` HOẶC `dataFB=`, không được cả hai.")
        if listener is not None and proxy is not None:
            raise ValueError(
                "Chế độ reuse listener dùng proxy của listener, không truyền riêng proxy."
            )

        self._listener = listener
        self._owns_bridge = listener is None  # standalone → ta tự đóng

        # Standalone-only state
        self.dataFB: dict[str, Any] | None = dataFB
        self.log_level = log_level
        self.device_path = device_path
        self.e2ee_memory_only = e2ee_memory_only
        self._binary_path_override = binary_path
        self._proxy = normalize_proxy(proxy)
        self._account_transport: AccountTransport | None = (
            current_account_transport() if self._owns_bridge else None
        )
        self._lifecycle_lock = threading.Lock()
        self._connecting: _ConnectAttempt | None = None
        self._bridge: Optional[_BridgeProcess] = None
        self._connected = False
        self._e2ee_connected = False

        # Compat fields giống _send.api
        self.results: dict[str, Any] = {}
        self.chat_jid: str | None = None
        self.content: str | None = None
        self.replyToId: str | None = None
        self.replyToSenderJid: str | None = None

    # ------------------------------------------------------------------
    @property
    def bridge(self) -> _BridgeProcess:  # Lấy bridge của listener hoặc của bên gửi.
        """Lấy bridge đang dùng (của listener hoặc của chính sender)."""
        if self._listener is not None:
            br = self._listener._bridge
            if br is None:
                raise RuntimeError(
                    "Listener chưa connect — gọi listener.connect_mqtt() "
                    "(thường trong daemon thread) trước khi send."
                )
            return br
        with self._lifecycle_lock:
            br = self._bridge
        if br is None:
            raise RuntimeError(
                "Standalone sender chưa connect — gọi sender.connect() trước."
            )
        return br

    def _resolve_standalone_proxy(
        self,
    ) -> tuple[str | None, AccountTransport | None]:  # Chọn proxy cho bridge riêng.
        transport = current_account_transport() or self._account_transport
        effective_proxy = resolve_account_proxy(self._proxy, transport=transport)
        return effective_proxy, transport

    # ------------------------------------------------------------------
    def _begin_connect(
        self, enable_e2ee: bool
    ) -> _ConnectAttempt | None:  # Ngăn hai lượt kết nối chạy cùng lúc.
        if self._listener is not None:
            raise RuntimeError("connect() chỉ dùng cho standalone mode.")
        with self._lifecycle_lock:
            if self._connected:
                if enable_e2ee and not self._e2ee_connected:
                    raise RuntimeError(
                        "Sender chỉ kết nối kênh thường. Hãy đóng phiên hiện tại "
                        "và kết nối lại để bật E2EE."
                    )
                return None
            if self._connecting is not None:
                raise RuntimeError("Standalone sender đang kết nối.")
            self._connecting = _ConnectAttempt(enable_e2ee)
            return self._connecting

    def _connect_blocking(
        self, attempt: _ConnectAttempt, timeout: float
    ) -> None:  # Mở bridge và thu dọn nếu kết nối lỗi.
        try:
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout phải là số hữu hạn lớn hơn 0.")
            if self.dataFB is None:
                raise RuntimeError("Standalone sender không có dữ liệu phiên Facebook.")
            effective_proxy, transport = self._resolve_standalone_proxy()
            cfg: dict[str, Any] = {
                "cookies": _bridge_cookies(self.dataFB["cookieFacebook"]),
                "platform": "facebook",
                "logLevel": self.log_level,
                "e2eeMemoryOnly": self.e2ee_memory_only,
            }
            device_path = _resolve_device_path(self.device_path)
            if device_path:
                cfg["devicePath"] = device_path
            if effective_proxy is not None:
                cfg["proxy"] = effective_proxy

            binary = (
                Path(self._binary_path_override)
                if self._binary_path_override
                else _resolve_binary()
            )
            with self._lifecycle_lock:
                if self._connecting is not attempt:
                    raise BridgeError("Sender đã đóng trước khi khởi động bridge.")
            bridge = _BridgeProcess(binary)
            with self._lifecycle_lock:
                if self._connecting is attempt:
                    attempt.bridge = bridge
            if attempt.bridge is None:
                bridge.close()
                raise BridgeError("Sender đã đóng trong khi khởi động bridge.")
            if transport is not None and bridge._account_transport is None:
                bridge._account_transport = transport

            # Giữ timeout riêng cho từng RPC connect của sender. Giới hạn các
            # pha còn lại trên instance này, không đổi mặc định của listener.
            bridge.REGULAR_CONNECT_TIMEOUT = timeout
            bridge.E2EE_CONNECT_TIMEOUT = timeout
            bridge.CONTRACT_TIMEOUT = min(timeout, bridge.CONTRACT_TIMEOUT)
            bridge.NEW_CLIENT_TIMEOUT = min(timeout, bridge.NEW_CLIENT_TIMEOUT)
            bridge.HEALTH_RPC_TIMEOUT = min(timeout, bridge.HEALTH_RPC_TIMEOUT)
            bridge.REGULAR_READY_TIMEOUT = min(timeout, bridge.REGULAR_READY_TIMEOUT)
            bridge.E2EE_READY_TIMEOUT = min(timeout, bridge.E2EE_READY_TIMEOUT)
            attempt.info = bridge.connect_client(
                cfg,
                enable_e2ee=attempt.enable_e2ee,
                reconnect_policy=ReconnectPolicy(enabled=False),
            )
        except BaseException:
            failed = self._detach_bridge(attempt)
            if failed is not None:
                try:
                    failed.close()
                except Exception:
                    _logger.warning("Không đóng được bridge sau lỗi kết nối sender.")
            raise

    def _publish_connection(
        self, attempt: _ConnectAttempt
    ) -> dict[str, Any]:  # Chỉ nhận bridge của lượt kết nối còn hiệu lực.
        # Chỉ caller được công bố kết nối sau khi đã nhận kết quả từ worker.
        with self._lifecycle_lock:
            if self._connecting is not attempt or attempt.bridge is None:
                raise BridgeError("Sender đã đóng trong khi kết nối.")
            self._bridge = attempt.bridge
            self._connected = True
            self._e2ee_connected = attempt.enable_e2ee
            self._connecting = None
        return attempt.info

    def connect(
        self, *, enable_e2ee: bool = True, timeout: float = 120.0
    ) -> dict[str, Any]:  # Chờ các kênh của bridge riêng sẵn sàng.
        """Khởi động bridge riêng và chờ các kênh được yêu cầu sẵn sàng."""
        attempt = self._begin_connect(enable_e2ee)
        if attempt is None:
            return {"already": True}
        self._connect_blocking(attempt, timeout)
        return self._publish_connection(attempt)

    async def aconnect(
        self, *, enable_e2ee: bool = True, timeout: float = 120.0
    ) -> dict[str, Any]:  # Kết nối bất đồng bộ và đóng bridge nếu bị hủy.
        """Khi bị hủy, đóng đúng bridge của lượt này và đợi worker thoát."""
        attempt = self._begin_connect(enable_e2ee)
        if attempt is None:
            return {"already": True}
        try:
            worker = run_listener_worker(
                lambda: self._connect_blocking(attempt, timeout)
            )
        except BaseException:
            self._detach_bridge(attempt)
            raise
        try:
            # shield() trả về ngay nếu worker đã xong. Cho event loop xử lý
            # lệnh hủy đã xếp hàng trước khi công bố kết nối.
            if worker.done():
                await asyncio.sleep(0)
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            bridge = self._detach_bridge(attempt)
            await finish_listener_worker(
                worker, bridge.close if bridge is not None else None
            )
            raise
        return self._publish_connection(attempt)

    # ------------------------------------------------------------------
    def send(
        self,
        chat_jid: str | int,
        contentSend: str,
        replyMessage: str = "",
        replySenderJid: str | int = "",
        timeout: float = 180.0,
    ) -> dict[str, Any]:  # Gửi tin E2EE và ghi nhận trạng thái giao tin.
        """Gửi 1 tin nhắn E2EE text.

        :param chat_jid: JID đích, ví dụ Messenger JID
                 ``"100012345678@msgr"``.
                         Có thể truyền thẳng Facebook numeric ID
                         ``"100012345678"``; module sẽ tự đổi thành
                         ``"100012345678@msgr"``.
        :param contentSend: Nội dung text.
        :param replyMessage: ID message cần reply (tuỳ chọn).
        :param replySenderJid: JID người gửi message gốc (bắt buộc nếu reply).
        :return: Dict với cùng schema của ``_send.api.send``::

                    {"success": 1,
                     "payload": {"messageID": str, "timestamp": int}}

                 hoặc::

                    {"uncertain": 1,
                     "payload": {"messageID": str,
                                 "timestamp": int,
                                 "deliveryStatus": "unknown",
                                 "retryable": False}}

                 hoặc::

                    {"error": 1,
                     "payload": {"error-decription": str, "error-code": str}}
        """
        try:
            normalized_chat_jid = normalize_chat_jid(chat_jid)
            normalized_reply_sender_jid = (
                normalize_chat_jid(replySenderJid) if replySenderJid else ""
            )
        except ValueError as exc:
            result: dict[str, Any] = {
                "error": 1,
                "payload": {
                    "error-decription": str(exc),
                    "error-code": "invalid_chat_jid",
                },
            }
            self.results = result
            return result

        content = str(contentSend)
        reply_to_id = replyMessage or ""
        try:
            data = self.bridge.call_blocking(
                "sendE2EEMessage",
                {
                    "chatJid": normalized_chat_jid,
                    "text": content,
                    "replyToId": reply_to_id,
                    "replyToSenderJid": normalized_reply_sender_jid,
                },
                timeout=timeout,
            )
        except BridgeError as exc:
            result = {
                "error": 1,
                "payload": {
                    "error-decription": str(exc),
                    "error-code": "bridge_error",
                },
            }
        except TransportError as exc:
            result = {
                "error": 1,
                "payload": {
                    "error-decription": str(exc),
                    "error-code": exc.reason,
                    "retry_after": exc.retry_after,
                },
            }
        except RuntimeError as exc:
            result = {
                "error": 1,
                "payload": {
                    "error-decription": str(exc),
                    "error-code": "not_connected",
                },
            }
        else:
            payload = {
                "messageID": data.get("messageId") or data.get("id"),
                "timestamp": data.get("timestampMs") or data.get("timestamp") or 0,
            }
            delivery_status = data.get("deliveryStatus")
            if isinstance(delivery_status, str) and delivery_status:
                payload["deliveryStatus"] = delivery_status
            if delivery_status == DELIVERY_STATUS_UNKNOWN:
                payload["retryable"] = False
                result = {"uncertain": 1, "payload": payload}
            else:
                result = {"success": 1, "payload": payload}

        # Các trường tương thích chỉ dùng để debug khi nhiều lệnh gửi chạy song song.
        self.chat_jid = normalized_chat_jid
        self.content = content
        self.replyToId = reply_to_id
        self.replyToSenderJid = normalized_reply_sender_jid
        self.results = result
        return result

    # ------------------------------------------------------------------
    async def asend(
        self,
        chat_jid: str | int,
        contentSend: str,
        replyMessage: str = "",
        replySenderJid: str | int = "",
        timeout: float = 180.0,
    ) -> dict[str, Any]:  # Gửi tin E2EE trên luồng riêng.
        """Gửi 1 tin nhắn E2EE text bất đồng bộ mà không chặn event loop."""
        return await asyncio.to_thread(
            self.send,
            chat_jid,
            contentSend,
            replyMessage,
            replySenderJid,
            timeout,
        )

    # ------------------------------------------------------------------
    def send_to_user(
        self,
        user_id: str | int,
        contentSend: str,
        replyMessage: str = "",
        replySenderJid: str | int = "",
        timeout: float = 180.0,
    ) -> dict[str, Any]:  # Gửi tin E2EE đến ID Facebook.
        """Gửi chủ động tới Facebook numeric ID.

        ``user_id="100012345678"`` sẽ được chuyển thành
        ``chat_jid="100012345678@msgr"`` trước khi gọi bridge.
        """
        return self.send(
            chat_jid=chat_jid_from_user_id(user_id),
            contentSend=contentSend,
            replyMessage=replyMessage,
            replySenderJid=replySenderJid,
            timeout=timeout,
        )

    async def asend_to_user(
        self,
        user_id: str | int,
        contentSend: str,
        replyMessage: str = "",
        replySenderJid: str | int = "",
        timeout: float = 180.0,
    ) -> dict[str, Any]:  # Gửi bất đồng bộ theo ID người dùng.
        """Phiên bản bất đồng bộ của ``send_to_user``."""
        return await asyncio.to_thread(
            self.send_to_user,
            user_id,
            contentSend,
            replyMessage,
            replySenderJid,
            timeout,
        )

    # ------------------------------------------------------------------
    def reply(
        self, evt_data: dict, contentSend: str, timeout: float = 180.0
    ) -> dict[str, Any]:  # Trả lời đúng tin và người gửi trong sự kiện.
        """Helper: reply trực tiếp từ ``data`` của event ``e2eeMessage``.

        ::

            @listener.on_message
            def handler(evt):
                if evt["type"] == "e2eeMessage" and evt["data"]["text"] == "ping":
                    sender.reply(evt["data"], "pong")
        """
        return self.send(
            chat_jid=evt_data.get("chatJid", ""),
            contentSend=contentSend,
            replyMessage=evt_data.get("id", ""),
            replySenderJid=evt_data.get("senderJid", ""),
            timeout=timeout,
        )

    async def areply(
        self, evt_data: dict, contentSend: str, timeout: float = 180.0
    ) -> dict[str, Any]:  # Trả lời sự kiện E2EE trên luồng riêng.
        """Phiên bản bất đồng bộ của ``reply``."""
        return await asyncio.to_thread(self.reply, evt_data, contentSend, timeout)

    # ------------------------------------------------------------------
    def _detach_bridge(
        self, attempt: _ConnectAttempt | None = None
    ) -> _BridgeProcess | None:  # Tách bridge riêng và xóa trạng thái kết nối.
        if not self._owns_bridge:
            return None
        with self._lifecycle_lock:
            pending = self._connecting
            if attempt is not None and pending is not attempt:
                return None
            bridge = pending.bridge if pending is not None else self._bridge
            self._connecting = None
            self._bridge = None
            self._connected = False
            self._e2ee_connected = False
            return bridge

    def close(self) -> None:  # Chỉ đóng bridge do bên gửi quản lý.
        """Đóng bridge nếu sender tự sở hữu (standalone mode)."""
        bridge = self._detach_bridge()
        if bridge is not None:
            bridge.close()

    async def aclose(self) -> None:  # Chờ đóng bridge xong kể cả khi bị hủy.
        """Tách bridge hiện tại rồi chờ đóng xong, kể cả khi bị hủy nhiều lần."""
        bridge = self._detach_bridge()
        if bridge is None:
            return
        worker = run_listener_worker(bridge.close)
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            await finish_listener_worker(worker, None)
            raise

    def __enter__(self) -> "api":  # Kết nối bridge riêng khi vào khối with.
        if self._owns_bridge:
            self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # Đóng bridge riêng khi thoát with.
        self.close()

    async def __aenter__(self) -> "api":  # Chờ kết nối trước khi vào khối async with.
        if self._owns_bridge:
            await self.aconnect()
        return self

    async def __aexit__(
        self, exc_type: Any, exc: Any, tb: Any
    ) -> None:  # Chờ đóng bridge khi rời khối async with.
        await self.aclose()
