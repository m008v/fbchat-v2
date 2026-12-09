"""Prometheus/health endpoints, signed webhook adapter, and Redis reply relay."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
import hmac
import json
import logging
import math
import re
import secrets
import time
from typing import TYPE_CHECKING, Literal

import httpx

try:
    from aiohttp import web
except ImportError:
    raise ImportError("Cài fbchat-v2[webhook] để dùng HTTP adapter.") from None

from ._messaging._bot import BotManager, BotMessage, MessengerBot
from ._messaging._webhook_store import (
    WebhookRetryPolicy,
    WebhookStoreUnavailableError,
    _InMemoryReplyStore,
    _RedisReplyStore,
    parse_webhook_retry_after,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis

__all__ = [
    "DELIVERY_HEADER",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "WebhookAdapter",
    "WebhookRetryPolicy",
    "create_health_app",
    "sign_webhook",
]

_LOGGER = logging.getLogger(__name__)
DELIVERY_HEADER = "X-Fbchat-Delivery"
TIMESTAMP_HEADER = "X-Fbchat-Timestamp"
SIGNATURE_HEADER = "X-Fbchat-Signature"
_MAX_AGE = 300
_MAX_PENDING = 1024
_MAX_TEXT = 4096
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")
_NAMESPACE_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")


def sign_webhook(
    secret: bytes, timestamp: int, purpose: Literal["event", "reply"], body: bytes
) -> str:
    metadata = f"fbchat-v1.{purpose}.{timestamp}.".encode("ascii")
    return "sha256=" + hmac.digest(secret, metadata + body, "sha256").hex()


def create_health_app(manager: BotManager) -> web.Application:
    app = web.Application(client_max_size=32 * 1024)

    async def health(_: web.Request) -> web.Response:
        status = manager.health()
        return web.json_response(status, status=200 if status["ready"] else 503)

    async def live(_: web.Request) -> web.Response:
        status = manager.liveness()
        return web.json_response(status, status=200 if status["alive"] else 503)

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(
            text=manager.prometheus(),
            headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"},
        )

    app.router.add_get("/healthz", health)
    app.router.add_get("/livez", live)
    app.router.add_get("/metrics", metrics)
    return app


def _validate_webhook_url(endpoint: str) -> httpx.URL:
    if not isinstance(endpoint, str) or any(
        ch.isspace() or ord(ch) < 32 for ch in endpoint
    ):
        raise ValueError("URL webhook không hợp lệ.")
    try:
        url = httpx.URL(endpoint)
    except (httpx.InvalidURL, ValueError, TypeError):
        raise ValueError("URL webhook không hợp lệ.") from None
    loopback = url.host in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.host
        or url.username
        or url.password
        or url.fragment
        or (url.scheme != "https" and not (url.scheme == "http" and loopback))
    ):
        raise ValueError(
            "Webhook cần HTTPS hoặc HTTP loopback, không kèm thông tin đăng nhập."
        )
    return url


def _resolve_bots(
    target: MessengerBot | BotManager | Iterable[MessengerBot],
) -> tuple[dict[str, MessengerBot], Redis | None, str | None]:
    if isinstance(target, MessengerBot):
        return {target.name: target}, None, None
    if isinstance(target, BotManager):
        return dict(target._bots), target._redis, target._namespace
    if isinstance(target, (str, bytes)) or not isinstance(target, Iterable):
        raise TypeError("Cần MessengerBot, BotManager hoặc iterable các MessengerBot.")
    resolved: dict[str, MessengerBot] = {}
    for item in target:
        if not isinstance(item, MessengerBot):
            raise TypeError("Mỗi phần tử phải là thể hiện của MessengerBot.")
        if item.name in resolved:
            raise ValueError(f"Trùng alias bot trong WebhookAdapter: {item.name}.")
        resolved[item.name] = item
    return resolved, None, None


class WebhookAdapter:
    """Chuyển tin văn bản đến URL đã cấu hình, hỗ trợ retry và relay Redis đa worker."""

    def __init__(
        self,
        bot: MessengerBot | BotManager | Iterable[MessengerBot],
        *,
        endpoint: str,
        secret: bytes,
        redis: Redis | None = None,
        namespace: str | None = None,
        retry_policy: WebhookRetryPolicy | None = None,
        token_ttl: int = _MAX_AGE,
        max_pending: int = _MAX_PENDING,
        redis_timeout: float = 5.0,
        relay_timeout: float = 10.0,
        deduplicate_events: bool = True,
    ) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Cần khóa HMAC tối thiểu 32 byte.")
        url = _validate_webhook_url(endpoint)
        bots, manager_redis, manager_namespace = _resolve_bots(bot)
        effective_redis = redis if redis is not None else manager_redis
        if not bots and effective_redis is None:
            raise ValueError(
                "Cần ít nhất một MessengerBot hoặc Redis cho chế độ ingress."
            )

        resolved_namespace = (
            namespace
            if namespace is not None
            else (manager_namespace if manager_namespace is not None else "fbchat")
        )
        if (
            not isinstance(resolved_namespace, str)
            or _NAMESPACE_PATTERN.fullmatch(resolved_namespace) is None
        ):
            raise ValueError("Namespace Redis cần là alias ASCII.")

        if retry_policy is None:
            policy = WebhookRetryPolicy()
        elif isinstance(retry_policy, WebhookRetryPolicy):
            policy = retry_policy
        else:
            raise TypeError("retry_policy phải là WebhookRetryPolicy hoặc None.")

        if type(token_ttl) is not int or not 30 <= token_ttl <= 3600:
            raise ValueError("token_ttl phải là số nguyên từ 30 đến 3600 giây.")
        if type(max_pending) is not int or not 1 <= max_pending <= 65536:
            raise ValueError("max_pending phải là số nguyên từ 1 đến 65536.")
        for label, value in (
            ("redis_timeout", redis_timeout),
            ("relay_timeout", relay_timeout),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 < float(value) <= 60.0
            ):
                raise ValueError(f"{label} phải nằm trong khoảng (0, 60].")

        self._bots = bots
        self._bot: MessengerBot | None = (
            next(iter(bots.values())) if len(bots) == 1 else None
        )
        self._url = url
        self._secret = secret
        self._retry_policy = policy
        self._token_ttl = token_ttl
        self._deduplicate_events = bool(deduplicate_events)
        self._memory_store = _InMemoryReplyStore(
            token_ttl=token_ttl, max_pending=max_pending
        )
        self._pending = self._memory_store._pending
        self._redis_store: _RedisReplyStore | None = (
            _RedisReplyStore(
                effective_redis,
                secret=secret,
                namespace=resolved_namespace,
                token_ttl=token_ttl,
                redis_timeout=float(redis_timeout),
                relay_timeout=float(relay_timeout),
            )
            if effective_redis is not None
            else None
        )
        self._client: httpx.AsyncClient | None = None
        self._owned_client: httpx.AsyncClient | None = None
        self._forward_semaphore: asyncio.Semaphore | None = None
        self._relay_task: asyncio.Task[None] | None = None
        self._attached_apps: set[int] = set()
        self._registered_bots = False

    def _register_handlers(self) -> None:
        if self._registered_bots:
            return
        for bot in self._bots.values():
            bot.on_message(self._forward)
        self._registered_bots = True

    def attach(self, app: web.Application) -> None:
        app_id = id(app)
        if app_id in self._attached_apps:
            raise ValueError("WebhookAdapter đã được gắn vào ứng dụng này.")
        if _WEBHOOK_APP_KEY in app:
            raise ValueError("Ứng dụng đã gắn một WebhookAdapter khác.")
        app[_WEBHOOK_APP_KEY] = self
        self._attached_apps.add(app_id)
        app.router.add_post("/reply", self._reply)
        app.cleanup_ctx.append(self._http_client)
        self._register_handlers()

    async def __aenter__(self) -> WebhookAdapter:
        self._register_handlers()
        await self._open()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._close()

    async def _open(self) -> None:
        if self._owned_client is not None:
            return
        client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=self._retry_policy.request_timeout,
        )
        self._owned_client = client
        self._client = client
        self._forward_semaphore = asyncio.Semaphore(self._retry_policy.max_concurrency)
        if self._redis_store is not None and self._bots:
            try:
                await self._redis_store.refresh_presence(
                    {name: bot.ready for name, bot in self._bots.items()}
                )
            except WebhookStoreUnavailableError:
                _LOGGER.warning("Webhook failed to publish initial worker presence")
            self._relay_task = asyncio.create_task(self._relay_loop())

    async def _close(self) -> None:
        relay_task = self._relay_task
        self._relay_task = None
        if relay_task is not None:
            relay_task.cancel()
            await asyncio.gather(relay_task, return_exceptions=True)

        if self._redis_store is not None and self._bots:
            try:
                await self._redis_store.refresh_presence(
                    {name: False for name in self._bots},
                    release_all=True,
                )
            except WebhookStoreUnavailableError:
                pass

        owned_client = self._owned_client
        self._owned_client = None
        self._client = None
        self._forward_semaphore = None
        self._memory_store.clear()
        if owned_client is not None:
            await owned_client.aclose()

    async def _http_client(self, _: web.Application) -> AsyncIterator[None]:
        await self._open()
        try:
            yield
        finally:
            await self._close()

    async def _relay_loop(self) -> None:
        assert self._redis_store is not None
        while self._client is not None:
            ready_map = {name: bot.ready for name, bot in self._bots.items()}
            try:
                await self._redis_store.refresh_presence(ready_map)
            except WebhookStoreUnavailableError:
                await asyncio.sleep(0.2)
                continue

            ready_names = [name for name, is_ready in ready_map.items() if is_ready]
            if not ready_names:
                await asyncio.sleep(0.2)
                continue

            try:
                job = await self._redis_store.pop_relay_job(ready_names)
            except WebhookStoreUnavailableError:
                await asyncio.sleep(0.2)
                continue

            if job is None:
                continue

            request_id, message, text = job
            bot = self._bots.get(message.account)
            if bot is None or not bot.ready:
                await self._redis_store.push_relay_result(request_id, 503, "not_ready")
                continue
            status_code, payload = await self._execute_bot_reply(bot, message, text)
            await self._redis_store.push_relay_result(
                request_id, status_code, payload["status"]
            )

    async def _revoke_token(self, token: str) -> None:
        if self._redis_store is not None:
            await self._redis_store.revoke_token(token)
        else:
            self._memory_store.revoke_token(token)

    async def _deliver_with_retries(
        self,
        bot: MessengerBot,
        message: BotMessage,
        token: str,
        body: bytes,
        delivery_id: str,
        claimed_dedup: bool,
    ) -> None:
        policy = self._retry_policy
        ever_connected = False
        ambiguous_timeout = False

        for attempt in range(1, policy.max_attempts + 1):
            client = self._client
            if client is None or not bot._lease_valid():
                bot.metrics._webhook_failed()
                if not ambiguous_timeout:
                    await self._revoke_token(token)
                if claimed_dedup and not ever_connected and not ambiguous_timeout:
                    assert self._redis_store is not None
                    await self._redis_store.release_event(
                        message.account, message.message_id
                    )
                return

            timestamp = int(time.time())
            request = client.build_request(
                "POST",
                self._url,
                content=body,
                headers={
                    "Content-Type": "application/json",
                    DELIVERY_HEADER: delivery_id,
                    TIMESTAMP_HEADER: str(timestamp),
                    SIGNATURE_HEADER: sign_webhook(
                        self._secret, timestamp, "event", body
                    ),
                },
            )
            retryable = False
            retry_after: float | None = None
            try:
                response = await asyncio.wait_for(
                    client.send(request, stream=True), timeout=policy.request_timeout
                )
                try:
                    ever_connected = True
                    ambiguous_timeout = False
                    status_code = response.status_code
                    if 200 <= status_code < 300:
                        bot.metrics._webhook_forwarded()
                        return
                    retryable = policy.is_retryable_status(status_code)
                    if status_code in {429, 503}:
                        retry_after = parse_webhook_retry_after(
                            response.headers.get("Retry-After")
                        )
                finally:
                    await response.aclose()
            except (httpx.ConnectError, httpx.ConnectTimeout):
                ambiguous_timeout = False
                retryable = True
            except (httpx.TransportError, asyncio.TimeoutError):
                ambiguous_timeout = True
                retryable = True

            if not retryable or attempt >= policy.max_attempts:
                bot.metrics._webhook_failed()
                if not ambiguous_timeout:
                    await self._revoke_token(token)
                if claimed_dedup and not ever_connected and not ambiguous_timeout:
                    assert self._redis_store is not None
                    await self._redis_store.release_event(
                        message.account, message.message_id
                    )
                _LOGGER.warning("Webhook event delivery failed")
                return

            delay = policy.delay_for_attempt(attempt, retry_after=retry_after)
            bot.metrics._webhook_retried()
            await asyncio.sleep(delay)

    async def _forward(self, message: BotMessage) -> None:
        client = self._client
        bot = self._bots.get(message.account)
        if client is None or bot is None or not bot._lease_valid():
            return
        if len(message.text) > _MAX_TEXT:
            bot.metrics._dropped_event()
            return

        claimed_dedup = False
        if self._redis_store is not None and self._deduplicate_events:
            try:
                claimed = await self._redis_store.claim_event(
                    message.account, message.message_id
                )
            except WebhookStoreUnavailableError:
                bot.metrics._webhook_failed()
                _LOGGER.warning("Webhook deduplication store unavailable")
                return
            if not claimed:
                return
            claimed_dedup = bool(message.message_id)

        if self._redis_store is not None:
            try:
                token = await self._redis_store.issue_token(
                    message, account_ready=bot.ready
                )
            except WebhookStoreUnavailableError:
                if claimed_dedup:
                    await self._redis_store.release_event(
                        message.account, message.message_id
                    )
                bot.metrics._webhook_failed()
                _LOGGER.warning("Webhook token store unavailable")
                return
        else:
            token = self._memory_store.issue_token(message)

        body = json.dumps(
            {
                "type": "message",
                "account": message.account,
                "e2ee": message.e2ee,
                "text": message.text,
                "reply_token": token,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        delivery_id = secrets.token_hex(16)
        semaphore = self._forward_semaphore
        if semaphore is None:
            await self._deliver_with_retries(
                bot, message, token, body, delivery_id, claimed_dedup
            )
            return
        async with semaphore:
            await self._deliver_with_retries(
                bot, message, token, body, delivery_id, claimed_dedup
            )

    async def _execute_bot_reply(
        self, bot: MessengerBot, message: BotMessage, text: str
    ) -> tuple[int, dict[str, str]]:
        if not bot.ready:
            return 503, {"status": "not_ready"}
        try:
            result = await bot.reply(message, text)
        except Exception:
            return 502, {"status": "reply_failed"}
        if result.get("deliveryStatus") == "unknown":
            return 202, {"status": "delivery_unknown"}
        if not result.get("messageId"):
            return 502, {"status": "reply_failed"}
        return 200, {"status": "acknowledged"}

    async def _reply(self, request: web.Request) -> web.Response:
        if request.headers.get("Content-Encoding", "identity").lower() != "identity":
            return web.json_response({"status": "invalid_content_encoding"}, status=415)
        body = await request.read()
        timestamp_header = request.headers.get(TIMESTAMP_HEADER, "")
        signature = request.headers.get(SIGNATURE_HEADER, "")
        if not re.fullmatch(r"[0-9]{1,12}", timestamp_header) or not re.fullmatch(
            r"sha256=[0-9a-f]{64}", signature
        ):
            return web.json_response({"status": "unauthorized"}, status=401)
        timestamp = int(timestamp_header)
        expected = sign_webhook(self._secret, timestamp, "reply", body)
        if abs(time.time() - timestamp) > self._token_ttl or not hmac.compare_digest(
            signature, expected
        ):
            return web.json_response({"status": "unauthorized"}, status=401)
        if request.content_type != "application/json":
            return web.json_response({"status": "invalid_content_type"}, status=415)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            return web.json_response({"status": "invalid_request"}, status=400)
        if not isinstance(payload, dict) or set(payload) != {"reply_token", "text"}:
            return web.json_response({"status": "invalid_request"}, status=400)
        token, text = payload["reply_token"], payload["text"]
        if (
            not isinstance(token, str)
            or _TOKEN_PATTERN.fullmatch(token) is None
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > _MAX_TEXT
        ):
            return web.json_response({"status": "invalid_request"}, status=400)

        if self._redis_store is None:
            pending = self._memory_store.peek(token)
            if pending is None:
                return web.json_response({"status": "reply_expired"}, status=410)
            bot = self._bots.get(pending.account)
            if bot is None or not bot.ready:
                return web.json_response({"status": "not_ready"}, status=503)
            consumed = self._memory_store.consume(token)
            if consumed is None:
                return web.json_response({"status": "reply_expired"}, status=410)
            status_code, response_payload = await self._execute_bot_reply(
                bot, consumed, text
            )
            return web.json_response(response_payload, status=status_code)

        try:
            pending = await self._redis_store.peek_token(token)
            if pending is None:
                return web.json_response({"status": "reply_expired"}, status=410)

            local_bot = self._bots.get(pending.account)
            if local_bot is not None and local_bot.ready:
                consumed = await self._redis_store.consume_token(token)
                if consumed is None:
                    return web.json_response({"status": "reply_expired"}, status=410)
                status_code, response_payload = await self._execute_bot_reply(
                    local_bot, consumed, text
                )
                return web.json_response(response_payload, status=status_code)

            remote_ready = await self._redis_store.has_remote_ready_worker(
                pending.account
            )
            if not remote_ready:
                return web.json_response({"status": "not_ready"}, status=503)

            consumed = await self._redis_store.consume_token(token)
            if consumed is None:
                return web.json_response({"status": "reply_expired"}, status=410)
            status_code, response_payload = await self._redis_store.relay_reply(
                consumed, text
            )
            return web.json_response(response_payload, status=status_code)
        except WebhookStoreUnavailableError:
            return web.json_response({"status": "storage_unavailable"}, status=503)


_WEBHOOK_APP_KEY = web.AppKey("fbchat_webhook_adapter", WebhookAdapter)
