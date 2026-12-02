from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from fbchat_v2 import BotManager, BotMessage, EnvSessionStorage, MessengerBot
from fbchat_v2.webhook import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    WebhookAdapter,
    create_health_app,
    sign_webhook,
)


@pytest.mark.asyncio
async def test_webhook_sends_minimal_event_and_accepts_only_one_scoped_reply(
    monkeypatch,
):
    key = b"x" * 32
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED_FOR_TEST"))
    bot._listener = object()
    bot.metrics._connection_changed("connected")
    sent = AsyncMock(return_value={"messageId": "private-reply"})
    monkeypatch.setattr(bot, "reply", sent)
    adapter = WebhookAdapter(
        bot, endpoint="https://webhook.example.invalid/receive", secret=key
    )
    app = create_health_app(BotManager([bot]))
    adapter.attach(app)
    requests = []

    def collect(request):
        requests.append(request)
        return httpx.Response(204)

    async with TestClient(TestServer(app)) as client:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(collect)
        ) as mock_client:
            monkeypatch.setattr(adapter, "_client", mock_client)
            event = BotMessage(
                "support",
                "group@msgr",
                "private-message-id",
                "Xin chào",
                "private-sender",
            )
            await adapter._forward(event)

        (request,) = requests
        timestamp = int(request.headers[TIMESTAMP_HEADER])
        assert request.headers[SIGNATURE_HEADER] == sign_webhook(
            key, timestamp, "event", request.content
        )
        outbound = json.loads(request.content)
        assert set(outbound) == {"type", "account", "e2ee", "text", "reply_token"}
        assert outbound["text"] == "Xin chào"
        assert b"private-" not in request.content
        payload = json.dumps(
            {"reply_token": outbound["reply_token"], "text": "Chào bạn"}
        ).encode()

        async def reply(
            *, timestamp=timestamp, purpose="reply", body=payload, signature=None
        ):
            return await client.post(
                "/reply",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    TIMESTAMP_HEADER: str(timestamp),
                    SIGNATURE_HEADER: signature
                    or sign_webhook(key, timestamp, purpose, body),
                },
            )

        assert (await reply(purpose="event")).status == 401
        assert (await reply(timestamp=timestamp - 1000)).status == 401
        assert (
            await reply(
                body=payload + b" ",
                signature=sign_webhook(key, timestamp, "reply", payload),
            )
        ).status == 401
        foreign = json.dumps({**json.loads(payload), "thread_id": 7}).encode()
        assert (await reply(body=foreign)).status == 400
        responses = await asyncio.gather(reply(), reply())
        assert sorted(response.status for response in responses) == [200, 410]
        sent.assert_awaited_once_with(event, "Chào bạn")


@pytest.mark.asyncio
async def test_health_endpoints_expose_only_counts_and_selected_state():
    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED_FOR_TEST"))
    bot.metrics._received_message()
    bot.metrics._rpc_finished(0.02)
    bot.metrics._connection_changed("reconnecting", 1)
    bot.metrics._connection_changed("reconnecting", 1)
    async with TestClient(TestServer(create_health_app(BotManager([bot])))) as client:
        health = await client.get("/healthz")
        assert health.status == 503
        assert await health.json() == {
            "ready": False,
            "accounts": {
                "support": {"connection_state": "reconnecting", "ready": False}
            },
        }
        response = await client.get("/metrics")
        assert response.status == 200
        metrics = await response.text()
        assert 'fbchat_messages_received_total{account="support"} 1' in metrics
        assert 'fbchat_reconnects_total{account="support"} 1' in metrics
        assert (
            'fbchat_bridge_rpc_duration_seconds_count{account="support"} 1' in metrics
        )
