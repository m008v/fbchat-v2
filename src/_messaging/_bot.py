"""Async Messenger bot and account pool."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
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
from _messaging._listening_e2ee import listeningE2EEEvent
from _messaging._reconnect import ReconnectPolicy

if TYPE_CHECKING:
    from redis.asyncio import Redis

_LOGGER = logging.getLogger(__name__)
_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")
_LEASE_SECONDS = 30
_REDIS_TIMEOUT = 5


class BotError(RuntimeError):
    """Lỗi vòng đời bot với thông báo đã chuẩn hóa."""


@dataclass(frozen=True)
class BotMessage:
    account: str
    target: int | str = field(repr=False)
    message_id: str = field(repr=False)
    text: str = field(repr=False)
    sender_jid: str = field(default="", repr=False)

    @property
    def e2ee(self) -> bool:
        return isinstance(self.target, str)


class MessengerBot:
    """Một tài khoản có session, proxy và vòng đời listener riêng."""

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
    ) -> None:
        if not isinstance(name, str) or _ALIAS.fullmatch(name) is None:
            raise ValueError("Tên bot cần là alias ASCII, bắt đầu bằng chữ cái.")
        if type(queue_size) is not int or queue_size <= 0:
            raise ValueError("Kích thước queue phải là số nguyên dương.")
        self.name = name
        self.metrics = metrics if metrics is not None else BotMetrics()
        self._storage = storage
        self._proxy = normalize_proxy(proxy)
        self._enable_e2ee = enable_e2ee
        self._reconnect_policy = reconnect_policy
        self._binary_path = binary_path
        self._queue_size = queue_size
        self._running = False
        self._lease_deadline: float | None = None
        self._listener: listeningE2EEEvent | None = None
        self._handler: Callable[[BotMessage], Awaitable[None]] | None = None

    @property
    def ready(self) -> bool:
        return (
            self._listener is not None
            and self.metrics.snapshot().connection_state == "connected"
            and self._lease_valid()
        )

    def _lease_valid(self) -> bool:
        deadline = self._lease_deadline
        return deadline is None or time.monotonic() < deadline

    def on_message(
        self, handler: Callable[[BotMessage], Awaitable[None]]
    ) -> Callable[[BotMessage], Awaitable[None]]:
        self._handler = handler
        return handler

    async def run(self) -> None:
        if self._running:
            raise BotError("Bot đang chạy.")
        self._running = True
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
                listener._send_permitted = self._lease_valid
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
            self._listener = None
            self._running = False
            if self.metrics.snapshot().connection_state not in {
                "auth_required",
                "fatal",
            }:
                self.metrics._connection_changed("stopped")

    async def _run_listener(self, listener: listeningE2EEEvent, actor: str) -> None:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[BotMessage] = asyncio.Queue()
        slots = threading.BoundedSemaphore(self._queue_size)

        def forward(event: dict[str, object]) -> None:
            if self._handler is None or not self._lease_valid():
                return
            message = self._message_from_event(event, actor)
            if message is None:
                return
            if not slots.acquire(blocking=False):
                self.metrics._dropped_event()
                return
            loop.call_soon_threadsafe(queue.put_nowait, message)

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
    ) -> BotMessage | None:
        kind = event.get("type")
        data = event.get("data")
        if kind not in ("message", "e2eeMessage") or not isinstance(data, dict):
            return None
        sender = str(data.get("senderId") or "")
        text = data.get("text")
        message_id = data.get("id")
        if (
            not sender
            or sender == actor
            or not isinstance(message_id, str)
            or not message_id
            or not isinstance(text, str)
            or not text.strip()
        ):
            return None
        if kind == "e2eeMessage":
            chat_jid = data.get("chatJid")
            if isinstance(chat_jid, str) and chat_jid:
                return BotMessage(
                    self.name,
                    chat_jid,
                    message_id,
                    text,
                    str(data.get("senderJid") or ""),
                )
            return None
        thread_id = data.get("threadId")
        if type(thread_id) is int and 0 < thread_id < 2**63:
            return BotMessage(self.name, thread_id, message_id, text)
        return None

    async def _consume(
        self, queue: asyncio.Queue[BotMessage], slots: threading.BoundedSemaphore
    ) -> None:
        while True:
            message = await queue.get()
            slots.release()
            handler = self._handler
            if handler is not None and self._lease_valid():
                try:
                    await handler(message)
                except Exception:
                    _LOGGER.warning("Bot message handler failed")

    async def send_text(
        self,
        target: int | str,
        text: str,
        *,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:
        listener = self._listener
        if listener is None or not self.ready:
            raise BotError("Bot chưa sẵn sàng gửi tin.")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Cần nội dung tin nhắn.")
        if type(target) is int and 0 < target < 2**63:
            return await listener.send_message(target, text, reply_to_id)
        if isinstance(target, str) and "@" in target and self._enable_e2ee:
            return await listener.send_e2ee_message(
                target, text, reply_to_id, reply_to_sender_jid
            )
        raise ValueError("Cần thread ID hợp lệ hoặc JID E2EE.")

    async def reply(self, message: BotMessage, text: str) -> dict[str, object]:
        if message.account != self.name:
            raise BotError("Tin nhắn thuộc tài khoản khác.")
        return await self.send_text(
            message.target,
            text,
            reply_to_id=message.message_id,
            reply_to_sender_jid=message.sender_jid,
        )


def _storage_identity(
    storage: SessionStorage | RedisSessionStorage,
) -> tuple[str, object]:
    if isinstance(storage, (FileSessionStorage, EncryptedFileSessionStorage)):
        return "file", storage.filepath.resolve()
    if isinstance(storage, EnvSessionStorage):
        return "env", storage.env_var
    if isinstance(storage, RedisSessionStorage):
        return "redis", storage._name
    return "object", id(storage)


class _LeaseLost(BotError):
    pass


async def _update_lease(client: Redis, key: str, owner: str, *, release: bool) -> bool:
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
    ) -> None:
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

    def get(self, name: str) -> MessengerBot:
        return self._bots[name]

    def health(self) -> dict[str, object]:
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

    def prometheus(self) -> str:
        return prometheus_metrics(
            {name: bot.metrics for name, bot in self._bots.items()}
        )

    async def run(self) -> None:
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

    async def _run_account(self, bot: MessengerBot) -> None:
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

    async def _run_with_lease(self, bot: MessengerBot, client: Redis) -> None:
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

        async def renew() -> None:
            while True:
                await asyncio.sleep(_LEASE_SECONDS / 3)
                started = time.monotonic()
                try:
                    renewed = await asyncio.wait_for(
                        _update_lease(client, key, owner, release=False), _REDIS_TIMEOUT
                    )
                except Exception:
                    raise _LeaseLost("Không gia hạn được lease tài khoản.") from None
                if not renewed:
                    raise _LeaseLost("Đã mất lease tài khoản.")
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
