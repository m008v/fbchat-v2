"""Kho reply token cho WebhookAdapter, chính sách retry và relay đa worker qua Redis."""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import hmac
import json
import math
import random
import secrets
import time
from typing import TYPE_CHECKING, Any

from _messaging._router import (
    BotMessage,
)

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

    def __post_init__(self) -> None:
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

    def is_retryable_status(self, status_code: int) -> bool:
        return status_code in self.retryable_statuses

    def delay_for_attempt(
        self, attempt: int, *, retry_after: float | None = None
    ) -> float:
        """Tính thời gian chờ (giây) trước lần thử kế tiếp sau thất bại thứ `attempt`."""
        exponent = max(0, attempt - 1)
        computed = min(float(self.max_delay), float(self.base_delay) * (2**exponent))
        if self.jitter > 0:
            factor = _SYSTEM_RANDOM.uniform(1.0 - self.jitter, 1.0 + self.jitter)
            computed = min(float(self.max_delay), computed * factor)
        if retry_after is not None and math.isfinite(retry_after) and retry_after > 0:
            return min(float(self.max_retry_after), max(computed, float(retry_after)))
        return computed


def parse_webhook_retry_after(value: str | None) -> float | None:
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

    def __init__(self, secret: bytes, *, namespace: str) -> None:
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

    def token_digest(self, token: str) -> str:
        return hmac.digest(
            self._secret,
            b"fbchat-v1.webhook-token." + token.encode("ascii"),
            "sha256",
        ).hex()

    def dedup_digest(self, account: str, message_id: str) -> str:
        raw = f"fbchat-v1.webhook-dedup.{account}.{message_id}".encode("utf-8")
        return hmac.digest(self._secret, raw, "sha256").hex()

    def encode(self, *, scope: str, data: Mapping[str, object]) -> bytes:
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

    def decode(self, raw: bytes | str, *, scope: str) -> dict[str, Any] | None:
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


def _serialize_message(message: BotMessage) -> dict[str, object]:
    """Chỉ giữ siêu dữ liệu đích tối thiểu; không lưu text tin đến vào Redis."""
    return {
        "account": message.account,
        "target": message.target,
        "message_id": message.message_id,
        "sender_jid": message.sender_jid,
    }


def _deserialize_message(raw: object) -> BotMessage | None:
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

    def __init__(self, *, token_ttl: int, max_pending: int) -> None:
        self._token_ttl = token_ttl
        self._max_pending = max_pending
        self._pending: OrderedDict[str, tuple[float, BotMessage]] = OrderedDict()

    def _evict(self, now: float) -> None:
        while self._pending:
            expires, _ = next(iter(self._pending.values()))
            if expires > now and len(self._pending) < self._max_pending:
                break
            self._pending.popitem(last=False)

    def issue_token(self, message: BotMessage) -> str:
        now = time.monotonic()
        self._evict(now)
        token = secrets.token_urlsafe(24)
        self._pending[token] = (now + self._token_ttl, message)
        return token

    def revoke_token(self, token: str) -> None:
        self._pending.pop(token, None)

    def peek(self, token: str) -> BotMessage | None:
        entry = self._pending.get(token)
        if entry is None:
            return None
        expires, message = entry
        if expires <= time.monotonic():
            self._pending.pop(token, None)
            return None
        return message

    def consume(self, token: str) -> BotMessage | None:
        message = self.peek(token)
        if message is None:
            return None
        self._pending.pop(token, None)
        return message

    def clear(self) -> None:
        self._pending.clear()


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
    ) -> None:
        self._client = client
        self._namespace = namespace
        self._token_ttl = token_ttl
        self._redis_timeout = redis_timeout
        self._relay_timeout = relay_timeout
        self._worker_id = secrets.token_hex(16)
        self._cipher = _WebhookCipher(secret, namespace=namespace)

    def _token_key(self, token: str) -> str:
        return f"{self._namespace}:webhook:token:{self._cipher.token_digest(token)}"

    def _dedup_key(self, account: str, message_id: str) -> str:
        digest = self._cipher.dedup_digest(account, message_id)
        return f"{self._namespace}:webhook:dedup:{digest}"

    def _ready_key(self, account: str) -> str:
        return f"{self._namespace}:webhook:ready:{account}"

    def _outbox_key(self, account: str) -> str:
        return f"{self._namespace}:webhook:outbox:{account}"

    def _resp_key(self, request_id: str) -> str:
        return f"{self._namespace}:webhook:resp:{request_id}"

    async def claim_event(self, account: str, message_id: str) -> bool:
        from redis.exceptions import RedisError

        if not message_id:
            return True
        try:
            claimed = await asyncio.wait_for(
                self._client.set(
                    self._dedup_key(account, message_id),
                    b"1",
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

    async def release_event(self, account: str, message_id: str) -> None:
        from redis.exceptions import RedisError

        if not message_id:
            return
        try:
            await asyncio.wait_for(
                self._client.delete(self._dedup_key(account, message_id)),
                timeout=self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            return

    async def issue_token(self, message: BotMessage, *, account_ready: bool) -> str:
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
                await asyncio.wait_for(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không lưu được reply token vào Redis."
            ) from None
        return token

    async def revoke_token(self, token: str) -> None:
        from redis.exceptions import RedisError

        try:
            await asyncio.wait_for(
                self._client.delete(self._token_key(token)),
                timeout=self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            return

    async def _delete_ready_if_owner(self, account: str) -> None:
        from redis.exceptions import RedisError, WatchError

        key = self._ready_key(account)
        expected = self._worker_id.encode("ascii")
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                await asyncio.wait_for(pipe.watch(key), timeout=self._redis_timeout)
                current = await asyncio.wait_for(
                    pipe.get(key), timeout=self._redis_timeout
                )
                if current not in (self._worker_id, expected):
                    return
                pipe.multi()
                pipe.delete(key)
                await asyncio.wait_for(pipe.execute(), timeout=self._redis_timeout)
        except (WatchError, RedisError, asyncio.TimeoutError):
            return

    async def refresh_presence(
        self, ready_accounts: Mapping[str, bool], *, release_all: bool = False
    ) -> None:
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
                    await asyncio.wait_for(pipe.execute(), timeout=self._redis_timeout)
            except (RedisError, asyncio.TimeoutError):
                raise WebhookStoreUnavailableError(
                    "Không cập nhật được trạng thái worker trên Redis."
                ) from None
        for account in not_ready_names:
            await self._delete_ready_if_owner(account)

    async def peek_token(self, token: str) -> BotMessage | None:
        from redis.exceptions import RedisError

        key = self._token_key(token)
        try:
            raw = await asyncio.wait_for(
                self._client.get(key), timeout=self._redis_timeout
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đọc được reply token từ Redis."
            ) from None
        if raw is None:
            return None
        data = self._cipher.decode(raw, scope="token")
        message = _deserialize_message(data) if data is not None else None
        if message is None:
            try:
                await asyncio.wait_for(
                    self._client.delete(key), timeout=self._redis_timeout
                )
            except (RedisError, asyncio.TimeoutError):
                pass
            return None
        return message

    async def consume_token(self, token: str) -> BotMessage | None:
        from redis.exceptions import RedisError

        key = self._token_key(token)
        try:
            raw = await asyncio.wait_for(
                self._client.getdel(key), timeout=self._redis_timeout
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không xác nhận được reply token từ Redis."
            ) from None
        if raw is None:
            return None
        data = self._cipher.decode(raw, scope="token")
        return _deserialize_message(data) if data is not None else None

    async def has_remote_ready_worker(self, account: str) -> bool:
        from redis.exceptions import RedisError

        try:
            owner = await asyncio.wait_for(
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
            await self._delete_ready_if_owner(account)
            return False
        return bool(owner_str)

    async def relay_reply(
        self, message: BotMessage, text: str
    ) -> tuple[int, dict[str, str]]:
        from redis.exceptions import RedisError

        request_id = secrets.token_hex(16)
        outbox_key = self._outbox_key(message.account)
        resp_key = self._resp_key(request_id)
        payload = self._cipher.encode(
            scope="relay_req",
            data={
                "request_id": request_id,
                "message": _serialize_message(message),
                "text": text,
                "expires_at": time.time() + self._relay_timeout,
            },
        )
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.rpush(outbox_key, payload)
                pipe.expire(outbox_key, self._token_ttl)
                await asyncio.wait_for(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đẩy được lệnh phản hồi sang worker qua Redis."
            ) from None

        try:
            response = await asyncio.wait_for(
                self._client.blpop(resp_key, timeout=self._relay_timeout),
                timeout=self._relay_timeout + self._redis_timeout,
            )
        except asyncio.TimeoutError:
            return 504, {"status": "relay_timeout"}
        except RedisError:
            raise WebhookStoreUnavailableError(
                "Mất kết nối Redis khi chờ worker phản hồi."
            ) from None
        finally:
            try:
                await asyncio.wait_for(
                    self._client.delete(resp_key), timeout=self._redis_timeout
                )
            except (RedisError, asyncio.TimeoutError):
                pass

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

    async def pop_relay_job(
        self, ready_accounts: Sequence[str]
    ) -> tuple[str, BotMessage, str] | None:
        from redis.exceptions import RedisError

        if not ready_accounts:
            return None
        keys = [self._outbox_key(account) for account in ready_accounts]
        try:
            item = await asyncio.wait_for(
                self._client.blpop(keys, timeout=_RELAY_POLL_SECONDS),
                timeout=_RELAY_POLL_SECONDS + self._redis_timeout,
            )
        except (RedisError, asyncio.TimeoutError):
            raise WebhookStoreUnavailableError(
                "Không đọc được hàng đợi phản hồi từ Redis."
            ) from None
        if item is None or len(item) != 2:
            return None
        decoded = self._cipher.decode(item[1], scope="relay_req")
        if decoded is None:
            return None
        request_id = decoded.get("request_id")
        text = decoded.get("text")
        expires_at = decoded.get("expires_at")
        message = _deserialize_message(decoded.get("message"))
        if (
            not isinstance(request_id, str)
            or not request_id
            or not isinstance(text, str)
            or not isinstance(expires_at, (int, float))
            or isinstance(expires_at, bool)
            or expires_at <= time.time()
            or message is None
        ):
            return None
        return request_id, message, text

    async def push_relay_result(
        self, request_id: str, http_status: int, status: str
    ) -> None:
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
                await asyncio.wait_for(pipe.execute(), timeout=self._redis_timeout)
        except (RedisError, asyncio.TimeoutError):
            return
