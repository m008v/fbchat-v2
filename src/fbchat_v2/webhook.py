"""Prometheus/health endpoints and a signed webhook adapter."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Literal

import httpx

try:
    from aiohttp import web
except ImportError:
    raise ImportError("Cài fbchat-v2[webhook] để dùng HTTP adapter.") from None

from ._messaging._bot import BotManager, BotMessage, MessengerBot

TIMESTAMP_HEADER = "X-Fbchat-Timestamp"
SIGNATURE_HEADER = "X-Fbchat-Signature"
_MAX_AGE = 300
_MAX_PENDING = 1024
_MAX_TEXT = 4096
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")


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

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(
            text=manager.prometheus(),
            headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"},
        )

    app.router.add_get("/healthz", health)
    app.router.add_get("/metrics", metrics)
    return app


class WebhookAdapter:
    """Chuyển tin văn bản đến URL đã cấu hình và nhận phản hồi một lần."""

    def __init__(self, bot: MessengerBot, *, endpoint: str, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Cần khóa HMAC tối thiểu 32 byte.")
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
        self._bot = bot
        self._url = url
        self._secret = secret
        self._client: httpx.AsyncClient | None = None
        self._pending: OrderedDict[str, tuple[float, BotMessage]] = OrderedDict()

    def attach(self, app: web.Application) -> None:
        app.router.add_post("/reply", self._reply)
        app.cleanup_ctx.append(self._http_client)
        self._bot.on_message(self._forward)

    async def _http_client(self, _: web.Application) -> AsyncIterator[None]:
        async with httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=5
        ) as client:
            self._client = client
            try:
                yield
            finally:
                self._client = None
                self._pending.clear()

    async def _forward(self, message: BotMessage) -> None:
        client = self._client
        if client is None or message.account != self._bot.name:
            return
        if len(message.text) > _MAX_TEXT:
            self._bot.metrics._dropped_event()
            return
        now = time.monotonic()
        while self._pending:
            expires, _ = next(iter(self._pending.values()))
            if expires > now and len(self._pending) < _MAX_PENDING:
                break
            self._pending.popitem(last=False)
        token = secrets.token_urlsafe(24)
        self._pending[token] = (now + _MAX_AGE, message)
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
        timestamp = int(time.time())
        request = client.build_request(
            "POST",
            self._url,
            content=body,
            headers={
                "Content-Type": "application/json",
                TIMESTAMP_HEADER: str(timestamp),
                SIGNATURE_HEADER: sign_webhook(self._secret, timestamp, "event", body),
            },
        )
        response = await asyncio.wait_for(client.send(request, stream=True), timeout=8)
        try:
            response.raise_for_status()
        finally:
            await response.aclose()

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
        if abs(time.time() - timestamp) > _MAX_AGE or not hmac.compare_digest(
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
        pending = self._pending.get(token)
        if pending is None or pending[0] <= time.monotonic():
            self._pending.pop(token, None)
            return web.json_response({"status": "reply_expired"}, status=410)
        if not self._bot.ready:
            return web.json_response({"status": "not_ready"}, status=503)

        self._pending.pop(token)
        try:
            result = await self._bot.reply(pending[1], text)
        except Exception:
            return web.json_response({"status": "reply_failed"}, status=502)
        if result.get("deliveryStatus") == "unknown":
            return web.json_response({"status": "delivery_unknown"}, status=202)
        if not result.get("messageId"):
            return web.json_response({"status": "reply_failed"}, status=502)
        return web.json_response({"status": "acknowledged"})
