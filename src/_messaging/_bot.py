"""Async Messenger bot and account pool."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING

from _core._http import normalize_proxy
from _core._metrics import BotMetrics, prometheus_metrics
from _core._session import dataGetHome
from _core._storage import (
    EncryptedFileSessionStorage,
    EnvSessionStorage,
    FileSessionStorage,
    RedisSessionStorage,
    SessionStorage,
)
from _core._traffic import TransportError
from _core._transport import AccountTransport
from _messaging._bot_context import BotContext
from _messaging._bot_events import BotAttachment, BotEvent, BotMessage, EventKind
from _messaging._event_parser import parse_bridge_event
from _messaging._listening_e2ee import listeningE2EEEvent
from _messaging._reconnect import ReconnectPolicy
from _messaging._router import (
    BotRouter,
    ErrorHandler,
    EventHandler,
    Middleware,
    Predicate,
)

__all__ = [
    "BotAttachment",
    "BotContext",
    "BotError",
    "BotEvent",
    "BotManager",
    "BotMessage",
    "BotRouter",
    "EventKind",
    "MessengerBot",
]

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from _messaging._bridge_actions import BridgeActions

_LOGGER = logging.getLogger(__name__)
_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")
_LEASE_SECONDS = 30
_REDIS_TIMEOUT = 5
_UNHEALTHY_STATES = frozenset({"auth_required", "fatal", "lease_lost"})


class BotError(RuntimeError):
    """Lỗi vòng đời bot với thông báo đã chuẩn hóa."""


def _validate_target(
    target: int | str, *, enable_e2ee: bool
) -> bool:  # Phân biệt ID hội thoại thường với JID E2EE.
    """Trả về `True` nếu target là E2EE JID, `False` nếu là thread ID thường."""
    if type(target) is int and 0 < target < 2**63:
        return False
    if isinstance(target, str) and "@" in target and enable_e2ee:
        return True
    raise ValueError("Cần thread ID hợp lệ hoặc JID E2EE.")


class MessengerBot:
    """Một tài khoản có session, proxy, router sự kiện và vòng đời listener riêng."""

    def __init__(
        self,
        name: str,
        *,
        storage: SessionStorage | RedisSessionStorage,
        proxy: str | None = None,
        enable_e2ee: bool = True,
        metrics: BotMetrics | None = None,
        reconnect_policy: ReconnectPolicy | None = None,
        binary_path: str | None = None,
        queue_size: int = 128,
        router: BotRouter | None = None,
        include_self_events: bool = False,
    ) -> None:  # Cấu hình phiên, kết nối và router của bot.
        if not isinstance(name, str) or _ALIAS.fullmatch(name) is None:
            raise ValueError("Tên bot cần là alias ASCII, bắt đầu bằng chữ cái.")
        if type(queue_size) is not int or queue_size <= 0:
            raise ValueError("Kích thước queue phải là số nguyên dương.")
        if router is not None and not isinstance(router, BotRouter):
            raise TypeError("router phải là thể hiện của BotRouter hoặc None.")
        self.name = name
        self.metrics = metrics if metrics is not None else BotMetrics()
        self.router = router if router is not None else BotRouter()
        self._storage = storage
        self._proxy = normalize_proxy(proxy)
        self._enable_e2ee = enable_e2ee
        self._reconnect_policy = reconnect_policy
        self._binary_path = binary_path
        self._queue_size = queue_size
        self._include_self_events = bool(include_self_events)
        self._running = False
        self._lease_deadline: float | None = None
        self._listener: listeningE2EEEvent | None = None
        self._message_handlers: list[Callable[[BotMessage], Awaitable[None]]] = []

    @property
    def ready(self) -> bool:  # Kiểm tra kết nối và quyền dùng tài khoản.
        return (
            self._listener is not None
            and self.metrics.snapshot().connection_state == "connected"
            and self._lease_valid()
        )

    def _lease_valid(self) -> bool:  # Kiểm tra thời hạn lease nếu có.
        deadline = self._lease_deadline
        return deadline is None or time.monotonic() < deadline

    def on_message(
        self, handler: Callable[[BotMessage], Awaitable[None]]
    ) -> Callable[[BotMessage], Awaitable[None]]:  # Đăng ký hàm nhận tin văn bản.
        """Đăng ký callback nhận `BotMessage` văn bản (hỗ trợ nhiều handler)."""
        self._message_handlers.append(handler)
        return handler

    def use(self, middleware: Middleware) -> Middleware:  # Gắn middleware cho bot.
        return self.router.use(middleware)

    def include_router(self, router: BotRouter) -> BotRouter:  # Gắn router con vào bot.
        return self.router.include_router(router)

    def on_error(self, handler: ErrorHandler) -> ErrorHandler:  # Gắn hàm xử lý lỗi.
        return self.router.on_error(handler)

    def on_event(
        self,
        kind: EventKind,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler theo loại sự kiện.
        return self.router.on(kind, when=when, stop_on_match=stop_on_match)

    def command(
        self,
        name: str,
        *,
        aliases: Iterable[str] = (),
        prefix: str = "/",
        e2ee_only: bool = False,
        regular_only: bool = False,
        allowed_senders: Iterable[str | int] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = True,
    ) -> Callable[[EventHandler], EventHandler]:  # Đặt lệnh, bí danh và quyền gọi.
        return self.router.command(
            name,
            aliases=aliases,
            prefix=prefix,
            e2ee_only=e2ee_only,
            regular_only=regular_only,
            allowed_senders=allowed_senders,
            when=when,
            stop_on_match=stop_on_match,
        )

    def on_text(
        self,
        *,
        pattern: str | re.Pattern[str] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler theo mẫu văn bản.
        return self.router.on_text(
            pattern=pattern, when=when, stop_on_match=stop_on_match
        )

    def on_attachment(
        self,
        *,
        attachment_type: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler theo loại tệp.
        return self.router.on_attachment(
            attachment_type=attachment_type, when=when, stop_on_match=stop_on_match
        )

    def on_reaction(
        self,
        *,
        emoji: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Theo dõi lượt thả và gỡ cảm xúc.
        return self.router.on_reaction(
            emoji=emoji, when=when, stop_on_match=stop_on_match
        )

    def on_edit(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký callback khi tin bị sửa.
        return self.router.on_edit(when=when, stop_on_match=stop_on_match)

    def on_unsend(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký callback khi tin bị thu hồi.
        return self.router.on_unsend(when=when, stop_on_match=stop_on_match)

    def on_typing(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Theo dõi trạng thái đang gõ.
        return self.router.on_typing(when=when, stop_on_match=stop_on_match)

    def on_read_receipt(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Theo dõi xác nhận đã đọc tin nhắn.
        return self.router.on_read_receipt(when=when, stop_on_match=stop_on_match)

    async def run(self) -> None:  # Mở phiên và chạy listener đến khi dừng.
        if self._running:
            raise BotError("Bot đang chạy.")
        self._running = True
        stopped = threading.Event()
        self.metrics._connection_changed("starting")
        try:
            async with AccountTransport(proxy=self._proxy):
                session = await dataGetHome(storage=self._storage)
                if session is None:
                    self.metrics._connection_changed("auth_required")
                    raise BotError("Cần phiên Facebook hợp lệ.")
                listener = listeningE2EEEvent(
                    session,
                    enable_e2ee=self._enable_e2ee,
                    reconnect_policy=self._reconnect_policy,
                    binary_path=self._binary_path,
                    proxy=self._proxy,
                    metrics=self.metrics,
                )

                def lease_allows_write() -> bool:  # Chặn ghi khi dừng hoặc mất lease.
                    # Worker của lượt cũ không được dùng lease của lần chạy kế tiếp.
                    return not stopped.is_set() and self._lease_valid()

                listener._send_permitted = lease_allows_write
                self._listener = listener
                await self._run_listener(listener, str(session["FacebookID"]))
        except TransportError as error:
            state = "auth_required" if error.reason == "auth_required" else "fatal"
            self.metrics._connection_changed(state)
            raise BotError("Bot không thiết lập được phiên.") from None
        except Exception:
            if self.metrics.snapshot().connection_state != "auth_required":
                self.metrics._connection_changed("fatal")
            raise BotError("Vòng đời bot kết thúc với lỗi.") from None
        finally:
            stopped.set()
            self._listener = None
            self._running = False
            if self.metrics.snapshot().connection_state not in {
                "auth_required",
                "fatal",
            }:
                self.metrics._connection_changed("stopped")

    async def _run_listener(
        self, listener: listeningE2EEEvent, actor: str
    ) -> None:  # Chạy listener song song với tác vụ đọc hàng đợi.
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[BotEvent, bool]] = asyncio.Queue()
        slots = threading.BoundedSemaphore(self._queue_size)

        def forward(raw_event: dict[str, object]) -> None:  # Chuyển sự kiện về asyncio.
            if (
                not self._message_handlers and not self.router.has_handlers
            ) or not self._lease_valid():
                return
            event = parse_bridge_event(
                self.name,
                raw_event,
                actor=actor,
                include_self=self._include_self_events,
            )
            if event is None:
                return
            if not slots.acquire(blocking=False):
                self.metrics._dropped_event()
                return
            data = raw_event.get("data")
            upsert = isinstance(data, dict) and data.get("isStandaloneUpsert") is True
            loop.call_soon_threadsafe(queue.put_nowait, (event, upsert))

        listener.on_message(forward)
        worker = asyncio.create_task(listener.connect_mqtt())
        consumer = asyncio.create_task(self._consume(queue, slots))
        try:
            done, _ = await asyncio.wait(
                (worker, consumer), return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                await task
        finally:
            worker.cancel()
            consumer.cancel()
            await asyncio.gather(worker, consumer, return_exceptions=True)

    def _message_from_event(
        self, event: dict[str, object], actor: str
    ) -> BotMessage | None:  # Trích tin nhắn văn bản từ sự kiện bridge.
        parsed = parse_bridge_event(
            self.name, event, actor=actor, include_self=self._include_self_events
        )
        return parsed.to_bot_message() if parsed is not None else None

    async def _consume(
        self,
        queue: asyncio.Queue[tuple[BotEvent, bool]],
        slots: threading.BoundedSemaphore,
    ) -> None:  # Phân phối sự kiện và tránh gọi lệnh hai lần.
        # Upsert và insert xử lý tuần tự. Chỉ giữ dấu băm của lệnh đã gọi
        # để không chặn lệnh thật khi bản tạm không vượt qua điều kiện lọc.
        provisional: OrderedDict[bytes, tuple[float, set[bytes]]] = OrderedDict()
        while True:
            event, upsert = await queue.get()
            slots.release()
            if not self._lease_valid():
                continue
            if self._message_handlers:
                message = event.to_bot_message()
                if message is not None:
                    for handler in tuple(self._message_handlers):
                        if not self._lease_valid():
                            break
                        try:
                            await handler(message)
                        except Exception:
                            _LOGGER.warning("Bot message handler failed")
            if self.router.has_handlers and self._lease_valid():
                if event.kind != "message" or event.e2ee or not (upsert or provisional):
                    await self.router.dispatch(event, self)
                    continue
                now = time.monotonic()
                cutoff = now - listeningE2EEEvent._RECENT_MESSAGE_TTL
                while provisional and next(iter(provisional.values()))[0] < cutoff:
                    provisional.popitem(last=False)
                key = hashlib.sha256(event.message_id.encode("utf-8")).digest()
                previous = provisional.pop(key, None)
                handled: set[bytes] | None = previous[1] if previous else None
                if upsert:
                    handled = set()
                await self.router.dispatch(event, self, _handled_commands=handled)
                if upsert and handled:
                    provisional[key] = now, handled
                    if len(provisional) > listeningE2EEEvent._MAX_RECENT_MESSAGE_KEYS:
                        provisional.popitem(last=False)

    def _require_ready_listener(self) -> listeningE2EEEvent:  # Lấy listener sẵn sàng.
        listener = self._listener
        if listener is None or not self.ready:
            raise BotError("Bot chưa sẵn sàng gửi tin.")
        return listener

    def _require_actions(self) -> BridgeActions:  # Lấy bộ thao tác khi bot sẵn sàng.
        listener = self._require_ready_listener()
        try:
            actions = listener.actions
        except (AttributeError, RuntimeError) as error:
            raise BotError("Bridge actions chưa sẵn sàng.") from error
        if actions is None:
            raise BotError("Bridge actions chưa sẵn sàng.")
        return actions

    async def send_text(
        self,
        target: int | str,
        text: str,
        *,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi văn bản theo ID thường hoặc JID E2EE.
        listener = self._require_ready_listener()
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Cần nội dung tin nhắn.")
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            assert isinstance(target, int)
            return await listener.send_message(target, text, reply_to_id)
        assert isinstance(target, str)
        return await listener.send_e2ee_message(
            target, text, reply_to_id, reply_to_sender_jid
        )

    async def reply(
        self, message: BotMessage | BotEvent, text: str
    ) -> dict[str, object]:  # Trả lời tin thuộc đúng tài khoản bot.
        if message.account != self.name:
            raise BotError("Tin nhắn thuộc tài khoản khác.")
        if message.target is None:
            raise ValueError("Tin nhắn không có đích để phản hồi.")
        return await self.send_text(
            message.target,
            text,
            reply_to_id=message.message_id,
            reply_to_sender_jid=message.sender_jid,
        )

    async def react(
        self,
        target: int | str,
        message_id: str,
        emoji: str,
        *,
        sender_jid: str = "",
    ) -> dict[str, object]:  # Thêm hoặc gỡ cảm xúc theo loại hội thoại.
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            assert isinstance(target, int)
            return await actions.send_reaction(target, message_id, emoji)
        assert isinstance(target, str)
        return await actions.send_e2ee_reaction(target, message_id, sender_jid, emoji)

    async def edit_message(
        self, target: int | str, message_id: str, new_text: str
    ) -> dict[str, object]:  # Sửa nội dung tin thường hoặc E2EE.
        if not isinstance(new_text, str) or not new_text.strip():
            raise ValueError("Cần nội dung tin nhắn mới.")
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            return await actions.edit_message(message_id, new_text)
        assert isinstance(target, str)
        return await actions.edit_e2ee_message(target, message_id, new_text)

    async def unsend_message(
        self, target: int | str, message_id: str
    ) -> dict[str, object]:  # Thu hồi tin thường hoặc E2EE.
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            return await actions.unsend_message(message_id)
        assert isinstance(target, str)
        return await actions.unsend_e2ee_message(target, message_id)

    async def send_typing(
        self,
        target: int | str,
        *,
        is_typing: bool = True,
        is_group: bool = False,
        thread_type: int = 1,
    ) -> dict[str, object]:  # Bật hoặc tắt trạng thái đang gõ.
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            assert isinstance(target, int)
            return await actions.send_typing_indicator(
                target, is_typing, is_group=is_group, thread_type=thread_type
            )
        assert isinstance(target, str)
        return await actions.send_e2ee_typing(target, is_typing)

    async def mark_read(
        self, thread_id: int, watermark_ts: int
    ) -> dict[str, object]:  # Đánh dấu đã đọc đến mốc thời gian đã cho.
        if type(thread_id) is not int or not (0 < thread_id < 2**63):
            raise ValueError("Cần thread ID số nguyên dương hợp lệ.")
        if type(watermark_ts) is not int or watermark_ts <= 0:
            raise ValueError("watermark_ts phải là timestamp dương.")
        actions = self._require_actions()
        return await actions.mark_read(thread_id, watermark_ts)

    async def send_image(
        self,
        target: int | str,
        data: bytes,
        *,
        filename: str = "image.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi ảnh kèm chú thích nếu có.
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            assert isinstance(target, int)
            return await actions.send_image(
                target,
                data,
                filename=filename,
                caption=caption,
                reply_to_id=reply_to_id,
            )
        assert isinstance(target, str)
        return await actions.send_e2ee_image(
            target,
            data,
            mime_type=mime_type,
            caption=caption,
            width=width,
            height=height,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def send_file(
        self,
        target: int | str,
        data: bytes,
        filename: str,
        *,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi tệp thường hoặc tài liệu E2EE.
        actions = self._require_actions()
        is_e2ee = _validate_target(target, enable_e2ee=self._enable_e2ee)
        if not is_e2ee:
            assert isinstance(target, int)
            return await actions.send_file(
                target,
                data,
                filename,
                mime_type=mime_type,
                caption=caption,
                reply_to_id=reply_to_id,
            )
        assert isinstance(target, str)
        return await actions.send_e2ee_document(
            target,
            data,
            filename,
            mime_type=mime_type,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def send_audio(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "audio/ogg; codecs=opus",
        duration: int = 0,
        ptt: bool = True,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi âm thanh hoặc tin nhắn thoại qua E2EE.
        actions = self._require_actions()
        if not _validate_target(chat_jid, enable_e2ee=self._enable_e2ee):
            raise ValueError("send_audio cần JID hội thoại E2EE hợp lệ.")
        return await actions.send_e2ee_audio(
            chat_jid,
            data,
            mime_type=mime_type,
            duration=duration,
            ptt=ptt,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def send_video(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "video/mp4",
        caption: str = "",
        width: int = 0,
        height: int = 0,
        duration: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi video kèm chú thích qua E2EE.
        actions = self._require_actions()
        if not _validate_target(chat_jid, enable_e2ee=self._enable_e2ee):
            raise ValueError("send_video cần JID hội thoại E2EE hợp lệ.")
        return await actions.send_e2ee_video(
            chat_jid,
            data,
            mime_type=mime_type,
            caption=caption,
            width=width,
            height=height,
            duration=duration,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def send_sticker(
        self,
        chat_jid: str,
        data: bytes,
        *,
        mime_type: str = "image/webp",
        width: int = 0,
        height: int = 0,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:  # Gửi nhãn dán đến hội thoại E2EE.
        actions = self._require_actions()
        if not _validate_target(chat_jid, enable_e2ee=self._enable_e2ee):
            raise ValueError("send_sticker cần JID hội thoại E2EE hợp lệ.")
        return await actions.send_e2ee_sticker(
            chat_jid,
            data,
            mime_type=mime_type,
            width=width,
            height=height,
            reply_to_id=reply_to_id,
            reply_to_sender_jid=reply_to_sender_jid,
        )

    async def download_attachment(
        self, attachment: BotAttachment
    ) -> bytes:  # Tải tệp qua E2EE hoặc URL HTTPS.
        actions = self._require_actions()
        if attachment.is_e2ee_downloadable:
            if not self._enable_e2ee:
                raise ValueError("E2EE đang tắt trên bot này.")
            media_type = (
                "document"
                if attachment.type == "file"
                else ("audio" if attachment.type == "voice" else attachment.type)
            )
            result = await actions.download_e2ee_media(
                attachment.direct_path,
                attachment.media_key,
                attachment.media_sha256,
                attachment.media_enc_sha256,
                media_type,
                attachment.mime_type,
                attachment.file_size,
            )
            raw = result.get("data")
            if not isinstance(raw, bytes):
                raise BotError("Bridge không trả về dữ liệu media hợp lệ.")
            return raw
        if attachment.url:
            if not attachment.url.lower().startswith("https://"):
                raise ValueError("URL media phải sử dụng HTTPS.")
            return await actions.download_media(attachment.url)
        raise ValueError("Attachment không có URL hoặc thông tin giải mã E2EE.")


def _storage_identity(
    storage: SessionStorage | RedisSessionStorage,
) -> tuple[str, object]:  # Lấy định danh kho phiên để phát hiện trùng.
    if isinstance(storage, (FileSessionStorage, EncryptedFileSessionStorage)):
        return "file", storage.filepath.resolve()
    if isinstance(storage, EnvSessionStorage):
        return "env", storage.env_var
    if isinstance(storage, RedisSessionStorage):
        return "redis", storage._name
    return "object", id(storage)


class _LeaseLost(BotError):
    pass


async def _update_lease(
    client: Redis, key: str, owner: str, *, release: bool
) -> bool:  # Gia hạn hoặc trả lease nếu vẫn là chủ sở hữu.
    from redis.exceptions import WatchError

    try:
        async with client.pipeline(transaction=True) as pipeline:
            await pipeline.watch(key)
            current = await pipeline.get(key)
            if current not in (owner, owner.encode("ascii")):
                return False
            pipeline.multi()
            if release:
                pipeline.delete(key)
            else:
                pipeline.expire(key, _LEASE_SECONDS)
            return bool((await pipeline.execute())[0])
    except WatchError:
        return False


class BotManager:
    """Chạy nhiều bot, hỗ trợ shard cố định và lease Redis theo tài khoản."""

    def __init__(
        self,
        bots: Iterable[MessengerBot],
        *,
        redis: Redis | None = None,
        shard_index: int = 0,
        shard_count: int = 1,
        namespace: str = "fbchat",
    ) -> None:  # Kiểm tra cấu hình và chọn bot thuộc shard này.
        if (
            type(shard_index) is not int
            or type(shard_count) is not int
            or not 0 <= shard_index < shard_count
        ):
            raise ValueError("Shard index phải nằm trong số shard cấu hình.")
        if not isinstance(namespace, str) or _ALIAS.fullmatch(namespace) is None:
            raise ValueError("Namespace Redis cần là alias ASCII.")
        accounts: dict[str, MessengerBot] = {}
        stores: set[tuple[str, object]] = set()
        metric_instances: set[int] = set()
        for bot in bots:
            identity = _storage_identity(bot._storage)
            if (
                bot.name in accounts
                or identity in stores
                or id(bot.metrics) in metric_instances
            ):
                raise ValueError("Mỗi tài khoản cần alias, kho phiên và metrics riêng.")
            accounts[bot.name] = bot
            stores.add(identity)
            metric_instances.add(id(bot.metrics))
        self._bots = {
            name: bot
            for name, bot in accounts.items()
            if int.from_bytes(hashlib.sha256(name.encode("ascii")).digest()[:8], "big")
            % shard_count
            == shard_index
        }
        self._redis = redis
        self._namespace = namespace
        self._running = False

    def get(self, name: str) -> MessengerBot:  # Tra bot theo tên trong shard hiện tại.
        return self._bots[name]

    def health(self) -> dict[str, object]:  # Kiểm tra các bot đã sẵn sàng hay chưa.
        accounts = {
            name: {
                "connection_state": bot.metrics.snapshot().connection_state,
                "ready": bot.ready,
            }
            for name, bot in self._bots.items()
        }
        ready = bool(accounts) and all(
            account["ready"] for account in accounts.values()
        )
        return {"ready": ready, "accounts": accounts}

    def liveness(self) -> dict[str, object]:  # Xem từng bot còn hoạt động hay không.
        accounts: dict[str, dict[str, object]] = {}
        for name, bot in self._bots.items():
            state = bot.metrics.snapshot().connection_state
            accounts[name] = {
                "connection_state": state,
                "alive": state not in _UNHEALTHY_STATES,
            }
        alive = all(bool(account["alive"]) for account in accounts.values())
        return {"alive": alive, "accounts": accounts}

    def prometheus(self) -> str:  # Xuất số liệu các bot cho Prometheus.
        return prometheus_metrics(
            {name: bot.metrics for name, bot in self._bots.items()}
        )

    async def run(self) -> None:  # Chạy các bot trong shard song song.
        if self._running:
            raise BotError("Account pool đang chạy.")
        self._running = True
        tasks = [
            asyncio.create_task(self._run_account(bot)) for bot in self._bots.values()
        ]
        try:
            if tasks:
                await asyncio.wait(tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._running = False

    async def _run_account(
        self, bot: MessengerBot
    ) -> None:  # Chạy từng bot và ghi nhận lỗi.
        try:
            if self._redis is not None:
                await self._run_with_lease(bot, self._redis)
            else:
                await bot.run()
        except _LeaseLost:
            bot.metrics._connection_changed("lease_lost")
        except Exception:
            if bot.metrics.snapshot().connection_state != "auth_required":
                bot.metrics._connection_changed("fatal")
            _LOGGER.warning("Account worker stopped with an error")

    async def _run_with_lease(
        self, bot: MessengerBot, client: Redis
    ) -> None:  # Chạy bot khi còn giữ lease Redis.
        key = f"{self._namespace}:account-lease:{bot.name}"
        owner = secrets.token_hex(16)
        while True:
            started = time.monotonic()
            acquired = await asyncio.wait_for(
                client.set(key, owner, nx=True, ex=_LEASE_SECONDS), _REDIS_TIMEOUT
            )
            if acquired:
                bot._lease_deadline = started + _LEASE_SECONDS
                break
            bot.metrics._connection_changed("standby")
            await asyncio.sleep(_REDIS_TIMEOUT)

        async def renew() -> None:  # Gia hạn lease và chặn ghi khi mất quyền.
            while True:
                await asyncio.sleep(_LEASE_SECONDS / 3)
                started = time.monotonic()
                try:
                    renewed = await asyncio.wait_for(
                        _update_lease(client, key, owner, release=False), _REDIS_TIMEOUT
                    )
                except Exception:
                    bot._lease_deadline = 0.0
                    raise _LeaseLost("Không gia hạn được lease tài khoản.") from None
                if not renewed:
                    bot._lease_deadline = 0.0
                    raise _LeaseLost("Đã mất lease tài khoản.")
                if bot._lease_deadline == 0.0:
                    return
                bot._lease_deadline = started + _LEASE_SECONDS

        worker = asyncio.create_task(bot.run())
        heartbeat = asyncio.create_task(renew())
        try:
            await asyncio.wait((worker, heartbeat), return_when=asyncio.FIRST_COMPLETED)
            if heartbeat.done():
                await heartbeat
            await worker
        finally:
            bot._lease_deadline = 0.0
            heartbeat.cancel()
            worker.cancel()
            await asyncio.gather(worker, heartbeat, return_exceptions=True)
            try:
                await asyncio.wait_for(
                    _update_lease(client, key, owner, release=True), _REDIS_TIMEOUT
                )
            except Exception:
                _LOGGER.warning(
                    "Account lease release failed; expiry remains in effect"
                )
            finally:
                bot._lease_deadline = None
