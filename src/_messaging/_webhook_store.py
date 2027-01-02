"""Kho reply token cho WebhookAdapter, chính sách retry và relay đa worker qua Redis."""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
import hmac
import json
import logging
import math
import random
import secrets
import time
from typing import TYPE_CHECKING, Any, TypeVar

from _messaging._bot_events import BotMessage

if TYPE_CHECKING:
    from redis.asyncio import Redis

_MAX_REDIS_PAYLOAD_BYTES = 32 * 1024
_READY_TTL_SECONDS = 10
_RESP_TTL_SECONDS = 30
_RELAY_POLL_SECONDS = 0.5
_MAX_INT64 = 2**63
_DEFAULT_RETRYABLE_STATUSES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
_SYSTEM_RANDOM = random.SystemRandom()


class WebhookStoreUnavailableError(RuntimeError):
    """Lỗi kho Redis webhook đã được lọc dữ liệu nhạy cảm."""


@dataclass(frozen=True)
class WebhookRetryPolicy:
    """Chính sách retry outbound và giới hạn đồng thời cho WebhookAdapter."""

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 5.0
    max_retry_after: float = 15.0
    request_timeout: float = 8.0
    jitter: float = 0.25
    max_concurrency: int = 32
    retryable_statuses: frozenset[int] = _DEFAULT_RETRYABLE_STATUSES

    def __post_init__(self) -> None:  # Kiểm tra giới hạn gửi và thử lại webhook.
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 10:
            raise ValueError("max_attempts phải là số nguyên từ 1 đến 10.")
        for field_name, upper in (
            ("base_delay", 60.0),
            ("max_delay", 60.0),
            ("max_retry_after", 60.0),
            ("request_timeout", 60.0),
        ):
            value = getattr(self, field_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 < float(value) <= upper
            ):
                raise ValueError(f"{field_name} phải nằm trong khoảng (0, {upper:g}].")
        if self.base_delay > self.max_delay:
            raise ValueError("base_delay không được lớn hơn max_delay.")
        if (
            isinstance(self.jitter, bool)
            or not isinstance(self.jitter, (int, float))
            or not math.isfinite(self.jitter)
            or not 0.0 <= float(self.jitter) <= 1.0
        ):
            raise ValueError("jitter phải nằm trong khoảng [0.0, 1.0].")
        if (
            type(self.max_concurrency) is not int
            or not 1 <= self.max_concurrency <= 512
        ):
            raise ValueError("max_concurrency phải là số nguyên từ 1 đến 512.")
        if not isinstance(self.retryable_statuses, Iterable) or isinstance(
            self.retryable_statuses, (str, bytes)
        ):
            raise ValueError("retryable_statuses phải là tập mã HTTP hợp lệ.")
        normalized_statuses: set[int] = set()
        for code in self.retryable_statuses:
            if type(code) is not int or not 100 <= code <= 599:
                raise ValueError("Mỗi status retryable phải là mã HTTP 100..599.")
            normalized_statuses.add(code)
        object.__setattr__(self, "retryable_statuses", frozenset(normalized_statuses))

    def is_retryable_status(self, status_code: int) -> bool:  # Xét mã HTTP để thử lại.
        return status_code in self.retryable_statuses

    def delay_for_attempt(
        self, attempt: int, *, retry_after: float | None = None
    ) -> float:  # Tính thời gian chờ có xét Retry-After.
        """Tính thời gian chờ (giây) trước lần thử kế tiếp sau thất bại thứ `attempt`."""
        exponent = max(0, attempt - 1)
        computed = min(float(self.max_delay), float(self.base_delay) * (2**exponent))
        if self.jitter > 0:
            factor = _SYSTEM_RANDOM.uniform(1.0 - self.jitter, 1.0 + self.jitter)
            computed = min(float(self.max_delay), computed * factor)
        if retry_after is not None and math.isfinite(retry_after) and retry_after > 0:
            return min(float(self.max_retry_after), max(computed, float(retry_after)))
        return computed


def parse_webhook_retry_after(value: str | None) -> float | None:  # Đọc số giây chờ.
    """Đọc header `Retry-After` dạng giây hoặc HTTP-date thành độ trễ không âm."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.isascii() and stripped.isdecimal():
        delay = float(stripped)
        return delay if math.isfinite(delay) and delay >= 0 else None
    try:
        target = parsedate_to_datetime(stripped)
        if target.tzinfo is not None:
            return max(0.0, target.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return None


class _WebhookCipher:
    """Mã hóa payload Redis bằng khóa dẫn xuất HMAC-SHA256 từ `secret`."""

    def __init__(
        self, secret: bytes, *, namespace: str
    ) -> None:  # Tạo bộ mã hóa dữ liệu webhook cho Redis.
        try:
            from cryptography.fernet import Fernet, InvalidToken
        except ImportError:
            raise ImportError(
                "Cài fbchat-v2[redis-storage,webhook] để dùng kho webhook Redis mã hóa."
            ) from None
        derived = hmac.digest(secret, b"fbchat-v1.webhook-redis-cipher", "sha256")
        self._cipher = Fernet(base64.urlsafe_b64encode(derived))
        self._invalid_token = InvalidToken
        self._secret = secret
        self._namespace = namespace

    def token_digest(self, token: str) -> str:  # Tính HMAC cho token trả lời.
        return hmac.digest(
            self._secret,
            b"fbchat-v1.webhook-token." + token.encode("ascii"),
            "sha256",
        ).hex()

    def dedup_digest(
        self, account: str, message_id: str
    ) -> str:  # Tính HMAC theo tài khoản và ID tin nhắn.
        raw = f"fbchat-v1.webhook-dedup.{account}.{message_id}".encode("utf-8")
        return hmac.digest(self._secret, raw, "sha256").hex()

    def encode(
        self, *, scope: str, data: Mapping[str, object]
    ) -> bytes:  # Giới hạn kích thước rồi mã hóa dữ liệu.
        envelope = {
            "v": 1,
            "ns": self._namespace,
            "scope": scope,
            "data": dict(data),
        }
        serialized = json.dumps(
            envelope, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if len(serialized) > _MAX_REDIS_PAYLOAD_BYTES:
            raise ValueError("Payload webhook vượt quá giới hạn lưu trữ Redis.")
        return self._cipher.encrypt(serialized)

    def decode(
        self, raw: bytes | str, *, scope: str
    ) -> dict[str, Any] | None:  # Giải mã và kiểm tra phạm vi dữ liệu.
        if not isinstance(raw, (bytes, str)) or len(raw) > _MAX_REDIS_PAYLOAD_BYTES * 2:
            return None
        token = raw.encode("ascii") if isinstance(raw, str) else raw
        try:
            payload = json.loads(self._cipher.decrypt(token))
        except (self._invalid_token, ValueError, RecursionError, UnicodeDecodeError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("v") != 1
            or payload.get("ns") != self._namespace
            or payload.get("scope") != scope
        ):
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else None


def _serialize_message(
    message: BotMessage,
) -> dict[str, object]:  # Chỉ lưu thông tin cần để trả lời tin nhắn.
    """Chỉ giữ siêu dữ liệu đích tối thiểu; không lưu text tin đến vào Redis."""
    return {
        "account": message.account,
        "target": message.target,
        "message_id": message.message_id,
        "sender_jid": message.sender_jid,
    }


def _deserialize_message(raw: object) -> BotMessage | None:  # Khôi phục đích trả lời.
    if not isinstance(raw, dict):
        return None
    account = raw.get("account")
    target = raw.get("target")
    message_id = raw.get("message_id")
    sender_jid = raw.get("sender_jid", "")
    if not isinstance(account, str) or not account:
        return None
    if not isinstance(message_id, str) or not isinstance(sender_jid, str):
        return None
    if type(target) is int:
        if not 0 < target < _MAX_INT64:
            return None
    elif isinstance(target, str):
        if "@" not in target or not target:
            return None
    else:
        return None
    return BotMessage(
        account=account,
        target=target,
        message_id=message_id,
        text="",
        sender_jid=sender_jid,
    )


class _InMemoryReplyStore:
    """Kho token reply dùng một lần trong RAM cho một tiến trình đơn lẻ."""

    def __init__(
        self, *, token_ttl: int, max_pending: int
    ) -> None:  # Giới hạn số lượng và thời hạn token trong RAM.
        self._token_ttl = token_ttl
        self._max_pending = max_pending
        self._pending: OrderedDict[str, tuple[float, BotMessage]] = OrderedDict()

    def _evict(self, now: float) -> None:  # Loại token hết hạn hoặc cũ nhất khi đầy.
        while self._pending:
            expires, _ = next(iter(self._pending.values()))
            if expires > now and len(self._pending) < self._max_pending:
                break
            self._pending.popitem(last=False)

    def issue_token(self, message: BotMessage) -> str:  # Cấp token dùng một lần.
        now = time.monotonic()
        self._evict(now)
        token = secrets.token_urlsafe(24)
        self._pending[token] = (now + self._token_ttl, message)
        return token

    def revoke_token(self, token: str) -> None:  # Thu hồi token đang chờ trong RAM.
        self._pending.pop(token, None)

    def peek(self, token: str) -> BotMessage | None:  # Xem tin mà không dùng token.
        entry = self._pending.get(token)
        if entry is None:
            return None
        expires, message = entry
        if expires <= time.monotonic():
            self._pending.pop(token, None)
            return None
        return message

    def consume(self, token: str) -> BotMessage | None:  # Lấy tin rồi xóa token.
        message = self.peek(token)
        if message is None:
            return None
        self._pending.pop(token, None)
        return message

    def clear(self) -> None:  # Xóa toàn bộ token chờ trong RAM.
        self._pending.clear()


@dataclass(frozen=True)
class _RelayJob:
    request_id: str
    account: str
    token: str = field(repr=False)
    text: str = field(repr=False)
    expires_at: float


@dataclass(frozen=True)
class _ClaimedReply:
    message: BotMessage = field(repr=False)
    encrypted: bytes | str = field(repr=False)
    owner: str = field(repr=False)
    request_id: str | None = field(repr=False)


def _watch_conflict(error: BaseException) -> bool:  # Nhận diện xung đột Redis WATCH.
    """redis-py cũng báo WatchError khi mất kết nối, kể cả sau EXEC."""
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError
    from redis.exceptions import WatchError

    return isinstance(error, WatchError) and not isinstance(
        error.__cause__ or error.__context__,
        (RedisConnectionError, RedisTimeoutError, OSError),
    )


_T = TypeVar("_T")


async def _wait_io(
    operation: Awaitable[_T], *, timeout: float
) -> _T:  # Chờ I/O có thời hạn và dọn tác vụ khi hủy.
    # Trên Python 3.10–3.11, wait_for có thể nuốt yêu cầu hủy trùng nhịp
    # Redis hoặc HTTP trả kết quả. Luôn chờ tác vụ con dừng nếu bị hủy.
    task = asyncio.ensure_future(operation)
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
    except (asyncio.CancelledError, asyncio.TimeoutError):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    return task.result()


async def _finish_cleanup(operation: Awaitable[None]) -> None:  # Dọn xong mới báo hủy.
    """Hoàn token hoặc thu hồi lệnh đang chờ trước khi trả tín hiệu hủy."""
    task = asyncio.ensure_future(operation)
    cancelled = None
    while True:
        try:
            await asyncio.shield(task)
            break
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancelled = exc
        except WebhookStoreUnavailableError:
            if cancelled is None:
                raise
            logging.getLogger(__name__).warning("Webhook cleanup failed")
            break
    if cancelled is not None:
        raise cancelled


class _RedisReplyStore:
    """Kho token reply dùng một lần và kênh relay cross-worker qua Redis."""

    def __init__(
        self,
        client: Redis,
        *,
        secret: bytes,
        namespace: str,
        token_ttl: int,
        redis_timeout: float,
        relay_timeout: float,
        max_pending: int = 1024,
    ) -> None:  # Cấu hình kho Redis và tạo ID cho worker.
        self._client = client
        self._namespace = namespace
        self._token_ttl = token_ttl
        self._redis_timeout = redis_timeout
        self._relay_timeout = relay_timeout
        self._max_pending = max_pending
        self._worker_id = secrets.token_hex(16)
        self._cipher = _WebhookCipher(secret, namespace=namespace)

    def _token_key(self, token: str) -> str:  # Tạo khóa lưu token trả lời trên Redis.
        return f"{self._namespace}:webhook:token:{self._cipher.token_digest(token)}"

    def _reservation_key(self, token: str) -> str:  # Tạo khóa giữ chỗ cho một token.
        return f"{self._namespace}:webhook:hold:{self._cipher.token_digest(token)}"

    def _dedup_key(self, account: str, message_id: str) -> str:  # Tạo khóa chống trùng.
        digest = self._cipher.dedup_digest(account, message_id)
        return f"{self._namespace}:webhook:dedup:{digest}"

    def _ready_key(self, account: str) -> str:  # Đặt tên khóa báo worker sẵn sàng.
        # Tách worker cũ đã tiêu token ở ingress khỏi giao thức nhận token tại worker.
        return f"{self._namespace}:webhook:ready:v2:{account}"

    def _outbox_key(self, account: str) -> str:  # Xác định hàng đợi gửi của tài khoản.
        return f"{self._namespace}:webhook:outbox:v2:{account}"

    def _request_key(self, request_id: str) -> str:  # Tạo khóa lưu yêu cầu chuyển tiếp.
        return f"{self._namespace}:webhook:req:{request_id}"

    def _resp_key(self, request_id: str) -> str:  # Tạo khóa nhận kết quả chuyển tiếp.
        return f"{self._namespace}:webhook:resp:{request_id}"

    async def claim_event(
        self, account: str, message_id: str, delivery_id: str
    ) -> bool:  # Giành quyền gửi webhook để tránh trùng tin.
        from redis.exceptions import RedisError

        if not message_id:
            return True
        try:
            claimed = await _wait_io(
                self._client.set(
                    self._dedup_key(account, message_id),
                    delivery_id,
                    nx=True,
                    ex=self._token_ttl,
                ),
                timeout=self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không kiểm tra được khóa chống trùng sự kiện trên Redis."
            ) from None
        return bool(claimed)

    async def release_event(
        self, account: str, message_id: str, delivery_id: str
    ) -> None:  # Nhả khóa chống trùng của đúng lượt gửi.
        if message_id:
            await self._delete_if_owner(
                self._dedup_key(account, message_id), delivery_id
            )

    async def issue_token(
        self, message: BotMessage, *, account_ready: bool
    ) -> str:  # Cấp token và lưu đích trả lời đã mã hóa.
        from redis.exceptions import RedisError

        token = secrets.token_urlsafe(24)
        payload = self._cipher.encode(scope="token", data=_serialize_message(message))
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.set(self._token_key(token), payload, ex=self._token_ttl)
                if account_ready:
                    pipe.set(
                        self._ready_key(message.account),
                        self._worker_id.encode("ascii"),
                        ex=_READY_TTL_SECONDS,
                    )
                await _wait_io(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError, asyncio.CancelledError) as exc:
            # EXEC có thể đã ghi token trước khi ACK bị mất hoặc tác vụ bị hủy.
            await _finish_cleanup(
                self._delete_if_owner(self._token_key(token), payload.decode("ascii"))
            )
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise WebhookStoreUnavailableError(
                "Không lưu được reply token vào Redis."
            ) from None
        return token

    async def revoke_token(self, token: str) -> None:  # Thu hồi token chưa ai giữ.
        # Không xóa dấu sở hữu do worker /reply đã ghi trong lúc chờ HTTP.
        await self._delete_if_matches(
            self._token_key(token),
            lambda raw: self._cipher.decode(raw, scope="token") is not None,
            unless_present=self._reservation_key(token),
        )

    async def _delete_if_owner(
        self, key: str, owner: str
    ) -> None:  # Xóa khóa nếu còn quyền sở hữu.
        await self._delete_if_matches(
            key, lambda current: current in (owner, owner.encode("ascii"))
        )

    async def _delete_if_matches(
        self,
        key: str,
        matches: Callable[[bytes | str], bool],
        *,
        unless_present: str | None = None,
    ) -> None:  # Xóa khóa nếu điều kiện vẫn đúng khi ghi.
        from redis.exceptions import RedisError, WatchError

        try:
            async with self._client.pipeline(transaction=True) as pipe:
                keys = (key, unless_present) if unless_present else (key,)
                await _wait_io(pipe.watch(*keys), timeout=self._redis_timeout)
                if unless_present is not None:
                    held = await _wait_io(
                        pipe.exists(unless_present), timeout=self._redis_timeout
                    )
                    if held:
                        return
                current = await _wait_io(pipe.get(key), timeout=self._redis_timeout)
                if current is None or not matches(current):
                    return
                pipe.multi()
                pipe.delete(key)
                await _wait_io(pipe.execute(), timeout=self._redis_timeout)
        except WatchError:
            return
        except (RedisError, asyncio.TimeoutError):
            logging.getLogger(__name__).debug(
                "Webhook key cleanup failed, key will expire"
            )

    async def refresh_presence(
        self, ready_accounts: Mapping[str, bool], *, release_all: bool = False
    ) -> None:  # Cập nhật trạng thái sẵn sàng theo tài khoản.
        from redis.exceptions import RedisError

        owner_bytes = self._worker_id.encode("ascii")
        ready_names = [
            account
            for account, is_ready in ready_accounts.items()
            if is_ready and not release_all
        ]
        not_ready_names = [
            account
            for account, is_ready in ready_accounts.items()
            if release_all or not is_ready
        ]
        if ready_names:
            try:
                async with self._client.pipeline(transaction=True) as pipe:
                    for account in ready_names:
                        pipe.set(
                            self._ready_key(account),
                            owner_bytes,
                            ex=_READY_TTL_SECONDS,
                        )
                    await _wait_io(pipe.execute(), timeout=self._redis_timeout)
            except (RedisError, asyncio.TimeoutError):
                raise WebhookStoreUnavailableError(
                    "Không cập nhật được trạng thái worker trên Redis."
                ) from None
        for account in not_ready_names:
            await self._delete_if_owner(self._ready_key(account), self._worker_id)

    async def peek_token(
        self, token: str
    ) -> BotMessage | None:  # Tra đích khi token chưa bị giữ.
        from redis.exceptions import RedisError

        try:
            # Đọc cùng một thời điểm để không ghép token trước khi gửi với
            # dấu giữ chỗ đã được xóa sau khi gửi.
            raw, owner = await _wait_io(
                self._client.mget(self._token_key(token), self._reservation_key(token)),
                timeout=self._redis_timeout,
            )
            if raw is None or owner is not None:
                return None
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đọc được reply token từ Redis."
            ) from None
        data = self._cipher.decode(raw, scope="token")
        return _deserialize_message(data) if data is not None else None

    async def consume_token(
        self, token: str, *, request_id: str | None = None
    ) -> _ClaimedReply | None:  # Giữ chỗ tạm thời mà chưa dùng token.
        """Giữ chỗ có hạn. Worker chết ở bước này không làm mất token gốc."""
        from redis.exceptions import RedisError

        key = self._token_key(token)
        request_key = self._request_key(request_id) if request_id is not None else None
        hold = self._reservation_key(token)
        owner = f"{request_id or 'local'}:{secrets.token_hex(16)}"
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                keys = (key, request_key) if request_key else (key,)
                await _wait_io(pipe.watch(*keys), timeout=self._redis_timeout)
                ttl = math.ceil(self._relay_timeout * 1000)
                if request_key:
                    ttl = await _wait_io(
                        pipe.pttl(request_key), timeout=self._redis_timeout
                    )
                    if ttl <= 0:
                        return None
                raw = await _wait_io(pipe.get(key), timeout=self._redis_timeout)
                if raw is None:
                    return None
                data = self._cipher.decode(raw, scope="token")
                message = _deserialize_message(data) if data is not None else None
                if message is None:
                    return None
                claim = _ClaimedReply(message, raw, owner, request_id)
                pipe.multi()
                pipe.set(hold, owner, nx=True, px=ttl)
                result = await _wait_io(pipe.execute(), timeout=self._redis_timeout)
                return claim if result[0] else None
        except (RedisError, asyncio.TimeoutError, asyncio.CancelledError) as exc:
            if _watch_conflict(exc):
                return None
            await _finish_cleanup(self._delete_if_owner(hold, owner))
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise WebhookStoreUnavailableError(
                "Không giữ được reply token trong Redis."
            ) from None

    async def begin_send(
        self, token: str, claim: _ClaimedReply
    ) -> bool:  # Chỉ dùng token khi còn quyền giữ chỗ.
        """Chỉ chủ giữ chỗ hiện tại mới được tiêu token ngay trước bot.reply."""
        from redis.exceptions import RedisError

        key = self._token_key(token)
        hold = self._reservation_key(token)
        request = (self._request_key(claim.request_id),) if claim.request_id else ()
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                await _wait_io(
                    pipe.watch(key, hold, *request), timeout=self._redis_timeout
                )
                raw, owner = await _wait_io(
                    pipe.mget(key, hold), timeout=self._redis_timeout
                )
                if raw != claim.encrypted or owner not in (
                    claim.owner,
                    claim.owner.encode("ascii"),
                ):
                    return False
                if request and not await _wait_io(
                    pipe.exists(*request), timeout=self._redis_timeout
                ):
                    return False
                pipe.multi()
                pipe.set(key, claim.owner, xx=True, keepttl=True)
                pipe.delete(hold, *request)
                result = await _wait_io(pipe.execute(), timeout=self._redis_timeout)
                return bool(result[0])
        except (RedisError, asyncio.TimeoutError) as exc:
            if _watch_conflict(exc):
                return False
            raise WebhookStoreUnavailableError(
                "Không xác nhận được reply token từ Redis."
            ) from None

    async def restore_unsent(
        self, token: str, claim: _ClaimedReply
    ) -> None:  # Hoàn token cho tin chưa gửi, giữ nguyên hạn.
        """Giữ nguyên hạn gốc. Không tạo lại token đã hết hạn hoặc bị thu hồi."""
        await _finish_cleanup(self._restore_if_owner(token, claim))

    async def _restore_if_owner(
        self, token: str, claim: _ClaimedReply
    ) -> None:  # Nhả chỗ hoặc hoàn token nếu còn quyền.
        from redis.exceptions import RedisError

        key = self._token_key(token)
        hold = self._reservation_key(token)
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                await _wait_io(pipe.watch(key, hold), timeout=self._redis_timeout)
                current, owner = await _wait_io(
                    pipe.mget(key, hold), timeout=self._redis_timeout
                )
                owned = (claim.owner, claim.owner.encode("ascii"))
                pipe.multi()
                if owner in owned:
                    pipe.delete(hold)
                elif current in owned:
                    # EXEC đã tiêu token nhưng chưa gọi bot, kể cả khi mất ACK.
                    pipe.set(key, claim.encrypted, xx=True, keepttl=True)
                else:
                    return
                await _wait_io(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError) as exc:
            if _watch_conflict(exc):
                return
            raise WebhookStoreUnavailableError(
                "Không hoàn được reply token chưa gửi."
            ) from None

    async def has_remote_ready_worker(
        self, account: str
    ) -> bool:  # Tìm worker khác sẵn sàng trả lời.
        from redis.exceptions import RedisError

        try:
            owner = await _wait_io(
                self._client.get(self._ready_key(account)),
                timeout=self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không kiểm tra được worker hoạt động trên Redis."
            ) from None
        if owner is None:
            return False
        owner_str = (
            owner.decode("ascii", errors="ignore")
            if isinstance(owner, bytes)
            else str(owner)
        )
        if owner_str == self._worker_id:
            await self._delete_if_owner(self._ready_key(account), self._worker_id)
            return False
        return bool(owner_str)

    async def _enqueue_relay(
        self, outbox: str, request_id: str, payload: bytes, expires_at: float
    ) -> None:  # Xếp lệnh mới mà không bỏ lệnh còn hạn.
        """Giới hạn theo tài khoản, không loại lệnh còn hạn để lấy chỗ."""
        from redis.exceptions import WatchError

        request = self._request_key(request_id)
        while True:
            try:
                async with self._client.pipeline(transaction=True) as pipe:
                    await pipe.watch(outbox)
                    size = await pipe.llen(outbox)
                    full = size >= self._max_pending
                    if full:
                        # Ingress có thể đã chết trước khi dọn ID của chính nó.
                        oldest = await pipe.lindex(outbox, 0)
                        if isinstance(oldest, bytes):
                            oldest = oldest.decode("ascii", errors="replace")
                        if oldest is None:
                            continue
                        if await pipe.exists(self._request_key(oldest)):
                            raise WebhookStoreUnavailableError(
                                "Hàng đợi phản hồi Redis đã đầy."
                            )
                    remaining = math.ceil((expires_at - time.time()) * 1000)
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    pipe.multi()
                    if full:
                        pipe.lpop(outbox)
                    if size <= self._max_pending:
                        pipe.set(request, payload, px=remaining)
                        pipe.rpush(outbox, request_id)
                        pipe.expire(outbox, max(self._token_ttl, 60))
                    await pipe.execute()
                    if size <= self._max_pending:
                        return
            except WatchError as exc:
                if not _watch_conflict(exc):
                    raise
                # Một producer hoặc BLPOP đã thay đổi FIFO. Giới hạn thời gian
                # của toàn bộ lần enqueue do _wait_io bên ngoài quản lý.
                continue

    async def relay_reply(
        self, account: str, token: str, text: str
    ) -> tuple[int, dict[str, str]]:  # Nhờ worker khác trả lời và chờ kết quả.
        from redis.exceptions import RedisError

        request_id = secrets.token_hex(16)
        outbox_key = self._outbox_key(account)
        resp_key = self._resp_key(request_id)
        expires_at = time.time() + self._relay_timeout
        payload = self._cipher.encode(
            scope="relay_req",
            data={
                "request_id": request_id,
                "account": account,
                "token": token,
                "text": text,
                "expires_at": expires_at,
            },
        )
        queued = False
        try:
            await _wait_io(
                self._enqueue_relay(outbox_key, request_id, payload, expires_at),
                timeout=self._redis_timeout,
            )
            queued = True
            response = await _wait_io(
                self._client.blpop(resp_key, timeout=self._relay_timeout),
                timeout=self._relay_timeout + self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError) as exc:
            if queued and isinstance(exc, asyncio.TimeoutError):
                return 504, {"status": "relay_timeout"}
            raise WebhookStoreUnavailableError(
                "Mất kết nối Redis khi chờ worker phản hồi."
                if queued
                else "Không đẩy được lệnh phản hồi sang worker qua Redis."
            ) from None
        finally:
            # EXEC có thể đã chạy dù ingress bị hủy hoặc mất ACK.
            await _finish_cleanup(self._clear_relay_keys(outbox_key, request_id, token))

        if response is None or len(response) != 2:
            return 504, {"status": "relay_timeout"}
        decoded = self._cipher.decode(response[1], scope="relay_resp")
        if decoded is None:
            return 502, {"status": "reply_failed"}
        http_status = decoded.get("http_status")
        status_text = decoded.get("status")
        if type(http_status) is not int or not isinstance(status_text, str):
            return 502, {"status": "reply_failed"}
        return http_status, {"status": status_text}

    async def _clear_relay_keys(
        self, outbox: str, request_id: str, token: str
    ) -> None:  # Hủy lệnh chuyển tiếp trước khi nhả chỗ.
        from redis.exceptions import RedisError

        try:
            # Vô hiệu lệnh trước khi nhả giữ chỗ. Worker đang WATCH lệnh
            # sẽ không thể tiêu token sau khi ingress ngừng chờ.
            await _wait_io(
                self._client.delete(
                    self._request_key(request_id), self._resp_key(request_id)
                ),
                timeout=self._redis_timeout,
            )
            await _wait_io(
                self._client.lrem(outbox, 0, request_id), timeout=self._redis_timeout
            )
            prefix = request_id + ":"
            await self._delete_if_matches(
                self._reservation_key(token),
                lambda raw: (
                    raw.startswith(prefix)
                    if isinstance(raw, str)
                    else raw.startswith(prefix.encode("ascii"))
                ),
            )
        except (RedisError, asyncio.TimeoutError):
            logging.getLogger(__name__).debug(
                "Webhook relay cleanup failed, keys will expire"
            )

    async def pop_relay_job(
        self, ready_accounts: Sequence[str], *, busy: bool = False
    ) -> _RelayJob | None:  # Lấy và kiểm tra lệnh cho tài khoản sẵn sàng.
        from redis.exceptions import RedisError

        if not ready_accounts:
            return None
        keys = [self._outbox_key(account) for account in ready_accounts]
        # Xét lại các tài khoản vừa gửi xong mà không cần hủy BLPOP đang chờ.
        poll_seconds = 0.05 if busy else _RELAY_POLL_SECONDS
        try:
            item = await _wait_io(
                self._client.blpop(keys, timeout=poll_seconds),
                timeout=poll_seconds + self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đọc được hàng đợi phản hồi từ Redis."
            ) from None
        if item is None or len(item) != 2:
            return None
        request_id = item[1]
        if isinstance(request_id, bytes):
            if not request_id.isascii():
                return None
            request_id = request_id.decode("ascii")
        if not isinstance(request_id, str) or len(request_id) != 32:
            return None
        try:
            payload = await _wait_io(
                self._client.get(self._request_key(request_id)),
                timeout=self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đọc được lệnh phản hồi từ Redis."
            ) from None
        if payload is None:
            return None
        decoded = self._cipher.decode(payload, scope="relay_req")
        if decoded is None:
            return None
        text = decoded.get("text")
        expires_at = decoded.get("expires_at")
        account = decoded.get("account")
        token = decoded.get("token")
        if (
            decoded.get("request_id") != request_id
            or not isinstance(account, str)
            or account not in ready_accounts
            or not isinstance(token, str)
            or not token.isascii()
            or len(token) != 32
            or not isinstance(text, str)
            or not isinstance(expires_at, (int, float))
            or isinstance(expires_at, bool)
            or not math.isfinite(expires_at)
            or expires_at <= time.time()
        ):
            return None
        key = self._outbox_key(account)
        if item[0] not in (key, key.encode("ascii")):
            return None
        return _RelayJob(request_id, account, token, text, expires_at)

    async def push_relay_result(
        self, request_id: str, http_status: int, status: str
    ) -> None:  # Gửi kết quả đã mã hóa về worker yêu cầu.
        from redis.exceptions import RedisError

        resp_key = self._resp_key(request_id)
        payload = self._cipher.encode(
            scope="relay_resp",
            data={"http_status": http_status, "status": status},
        )
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.rpush(resp_key, payload)
                pipe.expire(resp_key, _RESP_TTL_SECONDS)
                await _wait_io(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError):
            return
