from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
import time
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis
import httpx
import pytest
from redis.exceptions import RedisError

from fbchat_v2 import BotManager, BotMessage, EnvSessionStorage, MessengerBot
from fbchat_v2.webhook import (
    DELIVERY_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    WebhookAdapter,
    WebhookRetryPolicy,
    create_health_app,
    sign_webhook,
)
from fbchat_v2._messaging._webhook_store import parse_webhook_retry_after


def _make_ready_bot(
    name: str, env_var: str, *, reply_id: str = "reply-id"
) -> tuple[MessengerBot, AsyncMock]:
    bot = MessengerBot(name, storage=EnvSessionStorage(env_var))
    bot._listener = object()
    bot.metrics._connection_changed("connected")
    sent = AsyncMock(return_value={"messageId": reply_id})
    bot.reply = sent  # type: ignore[method-assign]
    return bot, sent


def _reply_headers(
    secret: bytes, payload: bytes, *, timestamp: int | None = None
) -> dict[str, str]:
    ts = int(time.time()) if timestamp is None else timestamp
    return {
        "Content-Type": "application/json",
        TIMESTAMP_HEADER: str(ts),
        SIGNATURE_HEADER: sign_webhook(secret, ts, "reply", payload),
    }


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
        assert len(request.headers[DELIVERY_HEADER]) == 32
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
        live = await client.get("/livez")
        assert live.status == 200
        assert await live.json() == {
            "alive": True,
            "accounts": {
                "support": {"connection_state": "reconnecting", "alive": True}
            },
        }
        response = await client.get("/metrics")
        assert response.status == 200
        metrics = await response.text()
        assert 'fbchat_messages_received_total{account="support"} 1' in metrics
        assert 'fbchat_reconnects_total{account="support"} 1' in metrics
        assert 'fbchat_webhook_forwarded_total{account="support"} 0' in metrics
        assert (
            'fbchat_bridge_rpc_duration_seconds_count{account="support"} 1' in metrics
        )


def test_webhook_retry_policy_validation_and_retry_after():
    with pytest.raises(ValueError, match="max_attempts"):
        WebhookRetryPolicy(max_attempts=0)
    with pytest.raises(ValueError, match="base_delay"):
        WebhookRetryPolicy(base_delay=3.0, max_delay=1.0)
    with pytest.raises(ValueError, match="jitter"):
        WebhookRetryPolicy(jitter=1.5)
    with pytest.raises(ValueError, match="HTTP 100\\.\\.599"):
        WebhookRetryPolicy(retryable_statuses=[99])

    policy = WebhookRetryPolicy(
        max_attempts=4,
        base_delay=0.25,
        max_delay=2.0,
        max_retry_after=5.0,
        jitter=0.0,
    )
    assert policy.delay_for_attempt(1) == 0.25
    assert policy.delay_for_attempt(2) == 0.5
    assert policy.delay_for_attempt(3) == 1.0
    assert policy.delay_for_attempt(2, retry_after=3.0) == 3.0
    assert policy.delay_for_attempt(2, retry_after=99.0) == 5.0
    assert policy.is_retryable_status(429) is True
    assert policy.is_retryable_status(400) is False

    assert parse_webhook_retry_after("4") == 4.0
    assert parse_webhook_retry_after("not-a-date") is None
    future = datetime.now(timezone.utc) + timedelta(seconds=12)
    parsed = parse_webhook_retry_after(format_datetime(future))
    assert parsed is not None and 8.0 <= parsed <= 13.0


@pytest.mark.asyncio
async def test_webhook_retries_keep_delivery_id_and_honor_retry_after(monkeypatch):
    key = b"r" * 32
    bot, _ = _make_ready_bot("support", "UNUSED_RETRY")
    sleep_calls: list[float] = []
    sleep = asyncio.sleep

    async def fake_sleep(seconds: float) -> None:
        if seconds == 0:
            return await sleep(0)
        sleep_calls.append(seconds)

    monkeypatch.setattr("fbchat_v2.webhook.asyncio.sleep", fake_sleep)
    policy = WebhookRetryPolicy(
        max_attempts=3, base_delay=0.1, max_retry_after=2.0, jitter=0.0
    )
    adapter = WebhookAdapter(
        bot,
        endpoint="https://webhook.example.invalid/receive",
        secret=key,
        retry_policy=policy,
    )
    app = create_health_app(BotManager([bot]))
    adapter.attach(app)

    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx.ConnectError("temporary network failure", request=request)
        if len(attempts) == 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(204)

    async with TestClient(TestServer(app)) as client:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as mock_client:
            monkeypatch.setattr(adapter, "_client", mock_client)
            await adapter._forward(BotMessage("support", 42, "mid-1", "Xin chào lại"))

        assert len(attempts) == 3
        assert len({req.headers[DELIVERY_HEADER] for req in attempts}) == 1
        assert len({json.loads(req.content)["reply_token"] for req in attempts}) == 1
        assert sleep_calls == [0.1, 1.0]

        snap = bot.metrics.snapshot()
        assert (
            snap.webhook_forwarded,
            snap.webhook_retries,
            snap.webhook_failures,
        ) == (
            1,
            2,
            0,
        )
        metrics_text = await (await client.get("/metrics")).text()
        assert 'fbchat_webhook_forwarded_total{account="support"} 1' in metrics_text
        assert 'fbchat_webhook_retries_total{account="support"} 2' in metrics_text
        assert 'fbchat_webhook_failures_total{account="support"} 0' in metrics_text


@pytest.mark.asyncio
async def test_webhook_failure_revokes_token_on_400_but_keeps_on_read_timeout(
    monkeypatch,
):
    key = b"t" * 32
    bot, sent = _make_ready_bot("support", "UNUSED_TIMEOUT")

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("fbchat_v2.webhook.asyncio.sleep", fake_sleep)
    adapter = WebhookAdapter(
        bot,
        endpoint="https://webhook.example.invalid/receive",
        secret=key,
        retry_policy=WebhookRetryPolicy(max_attempts=2, base_delay=0.05, jitter=0.0),
    )
    app = create_health_app(BotManager([bot]))
    adapter.attach(app)

    mode = ["bad"]
    seen_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_tokens.append(json.loads(request.content)["reply_token"])
        if mode[0] == "bad":
            return httpx.Response(400)
        raise httpx.ReadTimeout("slow receiver", request=request)

    async with TestClient(TestServer(app)) as client:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as mock_client:
            monkeypatch.setattr(adapter, "_client", mock_client)
            await adapter._forward(BotMessage("support", 42, "mid-bad", "bad"))
            bad_token = seen_tokens[-1]
            mode[0] = "timeout"
            await adapter._forward(BotMessage("support", 42, "mid-to", "ambiguous"))
            timeout_token = seen_tokens[-1]

        assert (
            len(seen_tokens) == 3
        )  # 1 attempt for HTTP 400 + 2 attempts for ReadTimeout
        snap = bot.metrics.snapshot()
        assert snap.webhook_failures == 2
        assert snap.webhook_retries == 1

        bad_body = json.dumps({"reply_token": bad_token, "text": "nope"}).encode()
        bad_resp = await client.post(
            "/reply", data=bad_body, headers=_reply_headers(key, bad_body)
        )
        assert bad_resp.status == 410

        ok_body = json.dumps({"reply_token": timeout_token, "text": "ok"}).encode()
        ok_resp = await client.post(
            "/reply", data=ok_body, headers=_reply_headers(key, ok_body)
        )
        assert ok_resp.status == 200
        sent.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_redis", [False, True], ids=["ram", "redis"])
@pytest.mark.parametrize(
    ("first_error", "last_result", "reply_status", "deduplicated"),
    [
        pytest.param(
            httpx.ReadTimeout, httpx.ConnectError, 200, True, id="read-connect"
        ),
        pytest.param(httpx.ReadTimeout, 400, 200, True, id="read-400"),
        pytest.param(httpx.ReadTimeout, httpx.PoolTimeout, 200, True, id="read-pool"),
        pytest.param(httpx.PoolTimeout, httpx.PoolTimeout, 410, False, id="no-pool"),
        pytest.param(httpx.ConnectError, 400, 410, True, id="connect-400"),
        pytest.param(
            httpx.ConnectError, httpx.ConnectTimeout, 410, False, id="offline"
        ),
    ],
)
async def test_webhook_mixed_retries_preserve_uncertain_delivery(
    monkeypatch, use_redis, first_error, last_result, reply_status, deduplicated
):
    key = b"m" * 32
    bot, sent = _make_ready_bot("support", "UNUSED_MIXED")
    message = BotMessage("support", 42, "mid-mixed", "hello")
    attempts: list[httpx.Request] = []

    def receiver(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 1:
            raise first_error("first attempt", request=request)
        if len(attempts) == 2:
            if isinstance(last_result, int):
                return httpx.Response(last_result)
            raise last_result("retry", request=request)
        return httpx.Response(204)

    async with FakeRedis(server=FakeServer()) as redis:
        adapter = WebhookAdapter(
            bot,
            endpoint="https://webhook.example.invalid/receive",
            secret=key,
            redis=redis if use_redis else None,
            retry_policy=WebhookRetryPolicy(max_attempts=2, base_delay=0.001, jitter=0),
        )
        app = web.Application()
        adapter.attach(app)
        async with (
            TestClient(TestServer(app)) as client,
            httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as outbound,
        ):
            monkeypatch.setattr(adapter, "_client", outbound)
            await adapter._forward(message)
            assert len(attempts) == 2
            token = json.loads(attempts[0].content)["reply_token"]
            body = json.dumps({"reply_token": token, "text": "ok"}).encode()
            response = await client.post(
                "/reply", data=body, headers=_reply_headers(key, body)
            )
            assert response.status == reply_status
            assert sent.await_count == (1 if reply_status == 200 else 0)

            if use_redis:
                await adapter._forward(message)
                assert len(attempts) == (2 if deduplicated else 3)


@pytest.mark.asyncio
async def test_late_failure_cannot_release_a_newer_delivery(monkeypatch):
    bot, _ = _make_ready_bot("support", "UNUSED_CLAIM")
    event = BotMessage("support", 42, "same-id", "hello")
    delivered = []
    async with FakeRedis(server=FakeServer()) as db:
        adapter = WebhookAdapter(
            bot,
            endpoint="https://webhook.example.invalid/hook",
            secret=b"w" * 32,
            redis=db,
            retry_policy=WebhookRetryPolicy(max_attempts=1),
        )

        async def receiver(request):
            delivered.append(request.headers[DELIVERY_HEADER])
            if len(delivered) == 1:
                # Hết TTL trong khi lượt cũ còn chờ. Lượt mới đã nhận HTTP 204.
                await db.delete(adapter._redis_store._dedup_key("support", "same-id"))
                await adapter._forward(event)
                raise httpx.ConnectError("offline", request=request)
            return httpx.Response(204)

        async with (
            adapter,
            httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client,
        ):
            monkeypatch.setattr(adapter, "_client", client)
            await adapter._forward(event)
            await adapter._forward(event)
            assert len(delivered) == len(set(delivered)) == 2


@pytest.mark.asyncio
async def test_redis_cross_worker_reply_relay_and_atomic_single_use(monkeypatch):
    key = b"d" * 32
    alpha, sent_alpha = _make_ready_bot("alpha", "DEMO_ALPHA", reply_id="alpha-mid")
    beta, sent_beta = _make_ready_bot("beta", "DEMO_BETA", reply_id="beta-mid")

    fake_server = FakeServer()
    async with (
        FakeRedis(server=fake_server) as redis_a,
        FakeRedis(server=fake_server) as redis_b,
    ):
        manager_a = BotManager([alpha], redis=redis_a, namespace="prod")
        manager_b = BotManager([beta], redis=redis_b, namespace="prod")
        adapter_a = WebhookAdapter(
            manager_a, endpoint="https://webhook.example.invalid/hook", secret=key
        )
        adapter_b = WebhookAdapter(
            manager_b, endpoint="https://webhook.example.invalid/hook", secret=key
        )
        app_a = create_health_app(manager_a)
        app_b = create_health_app(manager_b)
        adapter_a.attach(app_a)
        adapter_b.attach(app_b)

        delivered: list[httpx.Request] = []

        def collect(request: httpx.Request) -> httpx.Response:
            delivered.append(request)
            return httpx.Response(204)

        async with (
            TestClient(TestServer(app_a)) as client_a,
            TestClient(TestServer(app_b)) as client_b,
        ):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(collect)
            ) as mock_client:
                monkeypatch.setattr(adapter_a, "_client", mock_client)
                incoming = BotMessage(
                    "alpha",
                    "thread@msgr",
                    "fb-secret-msg-id",
                    "Nội dung nhạy cảm tuyệt mật",
                    "sender@msgr",
                )
                await adapter_a._forward(incoming)

            raw_token = json.loads(delivered[0].content)["reply_token"]
            redis_keys = [
                k.decode("utf-8", errors="ignore")
                for k in await redis_a.keys("prod:webhook:*")
            ]
            assert any(k.startswith("prod:webhook:token:") for k in redis_keys)
            assert any(k.startswith("prod:webhook:dedup:") for k in redis_keys)
            for redis_key in redis_keys:
                assert raw_token not in redis_key
                assert "fb-secret-msg-id" not in redis_key
                val = await redis_a.get(redis_key)
                if val is not None:
                    assert b"nh\xe1\xba\xa1y c\xe1\xba\xa3m" not in val
                    assert b"thread@msgr" not in val
                    assert raw_token.encode("ascii") not in val

            # Send 10 concurrent replies across BOTH Worker A and Worker B
            reply_body = json.dumps(
                {"reply_token": raw_token, "text": "Phản hồi qua relay"}
            ).encode()
            responses = await asyncio.gather(
                client_b.post(
                    "/reply",
                    data=reply_body,
                    headers=_reply_headers(key, reply_body),
                ),
                *[
                    (client_b if i % 2 else client_a).post(
                        "/reply",
                        data=reply_body,
                        headers=_reply_headers(key, reply_body),
                    )
                    for i in range(9)
                ],
            )
            statuses = sorted(resp.status for resp in responses)
            assert statuses == [200] + [410] * 9
            sent_alpha.assert_awaited_once()
            replied_msg, replied_text = sent_alpha.await_args.args
            assert replied_msg.account == "alpha"
            assert replied_msg.target == "thread@msgr"
            assert replied_msg.message_id == "fb-secret-msg-id"
            assert replied_msg.sender_jid == "sender@msgr"
            assert replied_msg.text == ""
            assert replied_text == "Phản hồi qua relay"
            sent_beta.assert_not_awaited()


@pytest.mark.asyncio
async def test_redis_failover_and_not_ready_preserves_token(monkeypatch):
    key = b"f" * 32
    active, sent_active = _make_ready_bot("alpha", "DEMO_F1", reply_id="r1")
    standby, sent_standby = _make_ready_bot("alpha", "DEMO_F2", reply_id="r2")
    # Standby starts not ready
    standby._listener = None
    standby.metrics._connection_changed("standby")

    fake_server = FakeServer()
    async with (
        FakeRedis(server=fake_server) as redis_a,
        FakeRedis(server=fake_server) as redis_b,
    ):
        adapter_a = WebhookAdapter(
            active,
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_a,
        )
        adapter_b = WebhookAdapter(
            standby,
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_b,
        )
        app_a = create_health_app(BotManager([active], redis=redis_a))
        app_b = create_health_app(BotManager([standby], redis=redis_b))
        adapter_a.attach(app_a)
        adapter_b.attach(app_b)

        delivered: list[str] = []

        def collect(request: httpx.Request) -> httpx.Response:
            delivered.append(json.loads(request.content)["reply_token"])
            return httpx.Response(204)

        async with (
            TestClient(TestServer(app_a)) as client_a,
            TestClient(TestServer(app_b)) as client_b,
        ):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(collect)
            ) as mock_client:
                monkeypatch.setattr(adapter_a, "_client", mock_client)
                await adapter_a._forward(BotMessage("alpha", 12345, "m-failover", "hi"))

            reply_body = json.dumps(
                {"reply_token": delivered[0], "text": "Cứu bồ"}
            ).encode()

            # Active temporarily drops connection -> 503 not_ready without burning token
            active.metrics._connection_changed("reconnecting", 1)
            await asyncio.sleep(0.35)
            first_try = await client_a.post(
                "/reply",
                data=reply_body,
                headers=_reply_headers(key, reply_body),
            )
            assert first_try.status == 503
            assert (await first_try.json())["status"] == "not_ready"

            # Standby takes over active lease -> reply via client_a succeeds on standby
            standby._listener = object()
            standby.metrics._connection_changed("connected")
            await asyncio.sleep(0.35)
            second_try = await client_a.post(
                "/reply",
                data=reply_body,
                headers=_reply_headers(key, reply_body),
            )
            assert second_try.status == 200
            assert (await second_try.json())["status"] == "acknowledged"
            sent_active.assert_not_awaited()
            sent_standby.assert_awaited_once()
            _ = client_b


@pytest.mark.asyncio
async def test_stateless_http_ingress_relays_to_headless_worker(monkeypatch):
    key = b"i" * 32
    bot, sent = _make_ready_bot("support", "DEMO_INGRESS", reply_id="headless-mid")
    fake_server = FakeServer()
    async with (
        FakeRedis(server=fake_server) as redis_worker,
        FakeRedis(server=fake_server) as redis_ingress,
    ):
        manager = BotManager([bot], redis=redis_worker, namespace="cluster")
        worker_adapter = WebhookAdapter(
            manager, endpoint="https://webhook.example.invalid/hook", secret=key
        )
        ingress_adapter = WebhookAdapter(
            (),
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_ingress,
            namespace="cluster",
        )
        ingress_app = web.Application()
        ingress_adapter.attach(ingress_app)

        tokens: list[str] = []

        def collect(request: httpx.Request) -> httpx.Response:
            tokens.append(json.loads(request.content)["reply_token"])
            return httpx.Response(204)

        async with worker_adapter, TestClient(TestServer(ingress_app)) as client:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(collect)
            ) as mock_client:
                monkeypatch.setattr(worker_adapter, "_client", mock_client)
                await worker_adapter._forward(BotMessage("support", 777, "mid-7", "yo"))

            payload = json.dumps({"reply_token": tokens[0], "text": "pong"}).encode()
            resp = await client.post(
                "/reply", data=payload, headers=_reply_headers(key, payload)
            )
            assert resp.status == 200
            assert (await resp.json())["status"] == "acknowledged"
            sent.assert_awaited_once()


@pytest.mark.asyncio
async def test_redis_failover_deduplication_and_expired_lease_guard(monkeypatch):
    key = b"m" * 32
    bot_a, _ = _make_ready_bot("alpha", "DEMO_DUP_A")
    bot_b, _ = _make_ready_bot("alpha", "DEMO_DUP_B")
    fake_server = FakeServer()

    async with (
        FakeRedis(server=fake_server) as redis_a,
        FakeRedis(server=fake_server) as redis_b,
    ):
        adapter_a = WebhookAdapter(
            bot_a,
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_a,
            retry_policy=WebhookRetryPolicy(max_attempts=1),
        )
        adapter_b = WebhookAdapter(
            bot_b,
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_b,
            retry_policy=WebhookRetryPolicy(max_attempts=1),
        )

        fail_next = [True]
        delivered: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if fail_next[0]:
                raise httpx.ConnectError("down", request=request)
            delivered.append(json.loads(request.content)["text"])
            return httpx.Response(204)

        async with adapter_a, adapter_b:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as mock_client:
                monkeypatch.setattr(adapter_a, "_client", mock_client)
                monkeypatch.setattr(adapter_b, "_client", mock_client)

                duplicate_msg = BotMessage("alpha", 12, "mid-dup-1", "xin chào")
                # Worker A fails to connect -> dedup released so Worker B can deliver
                await adapter_a._forward(duplicate_msg)
                assert delivered == []

                fail_next[0] = False
                await adapter_b._forward(duplicate_msg)
                # Repeating same event on Worker A must now be deduplicated
                await adapter_a._forward(duplicate_msg)
                assert delivered == ["xin chào"]

                # Expired lease stops forwarding cleanly
                bot_b._lease_deadline = time.monotonic() - 5.0
                await adapter_b._forward(
                    BotMessage("alpha", 12, "mid-lease", "blocked")
                )
                assert delivered == ["xin chào"]


@pytest.mark.asyncio
async def test_multi_account_guards_livez_tampered_redis_and_storage_errors(
    monkeypatch,
):
    key = b"g" * 32
    bot_a, sent_a = _make_ready_bot("alpha", "DEMO_G_A", reply_id="ra")
    bot_b, sent_b = _make_ready_bot("beta", "DEMO_G_B", reply_id="rb")

    with pytest.raises(ValueError, match="Trùng alias"):
        WebhookAdapter(
            [bot_a, MessengerBot("alpha", storage=EnvSessionStorage("OTHER"))],
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
        )
    with pytest.raises(ValueError, match="ít nhất một"):
        WebhookAdapter((), endpoint="https://webhook.example.invalid/hook", secret=key)

    manager = BotManager([bot_a, bot_b])
    adapter = WebhookAdapter(
        [bot_a, bot_b], endpoint="https://webhook.example.invalid/hook", secret=key
    )
    app = create_health_app(manager)
    adapter.attach(app)
    with pytest.raises(ValueError, match="đã được gắn"):
        adapter.attach(app)
    with pytest.raises(ValueError, match="WebhookAdapter khác"):
        WebhookAdapter(
            bot_a, endpoint="https://webhook.example.invalid/hook", secret=key
        ).attach(app)

    # /livez transitions
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/livez")).status == 200
        bot_a.metrics._connection_changed("standby")
        assert (await client.get("/livez")).status == 200
        assert (await client.get("/healthz")).status == 503
        bot_a.metrics._connection_changed("lease_lost")
        assert (await client.get("/livez")).status == 503
        bot_a.metrics._connection_changed("connected")

        tokens: list[str] = []

        def collect(request: httpx.Request) -> httpx.Response:
            tokens.append(json.loads(request.content)["reply_token"])
            return httpx.Response(204)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(collect)
        ) as mock_client:
            monkeypatch.setattr(adapter, "_client", mock_client)
            await adapter._forward(BotMessage("alpha", 1, "m1", "a"))
            await adapter._forward(BotMessage("beta", 2, "m2", "b"))

        body_b = json.dumps({"reply_token": tokens[1], "text": "to beta"}).encode()
        resp = await client.post(
            "/reply", data=body_b, headers=_reply_headers(key, body_b)
        )
        assert resp.status == 200
        sent_b.assert_awaited_once()
        sent_a.assert_not_awaited()

    # Empty shard liveness stays 200 (alive) while healthz is 503
    empty_manager = next(
        candidate
        for idx in range(2)
        if not (
            candidate := BotManager([bot_a], shard_index=idx, shard_count=2)
        ).health()["accounts"]
    )
    async with TestClient(TestServer(create_health_app(empty_manager))) as client:
        assert (await client.get("/healthz")).status == 503
        assert (await client.get("/livez")).status == 200

    # Tampered ciphertext & Redis outage sanitization
    async with FakeRedis(server=FakeServer()) as redis_client:
        redis_adapter = WebhookAdapter(
            bot_a,
            endpoint="https://webhook.example.invalid/hook",
            secret=key,
            redis=redis_client,
        )
        redis_app = web.Application()
        redis_adapter.attach(redis_app)
        async with TestClient(TestServer(redis_app)) as client:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _: httpx.Response(204))
            ) as mock_client:
                monkeypatch.setattr(redis_adapter, "_client", mock_client)
                await redis_adapter._forward(BotMessage("alpha", 1, "m-tamp", "hi"))

            token_keys = await redis_client.keys("fbchat:webhook:token:*")
            assert len(token_keys) == 1
            await redis_client.set(token_keys[0], b"tampered-ciphertext", ex=60)
            bad_token = "A" * 32
            assert redis_adapter._redis_store is not None
            await redis_client.set(
                redis_adapter._redis_store._token_key(bad_token),
                b"tampered-ciphertext",
                ex=60,
            )
            tampered_body = json.dumps(
                {"reply_token": bad_token, "text": "test"}
            ).encode()
            tampered_resp = await client.post(
                "/reply",
                data=tampered_body,
                headers=_reply_headers(key, tampered_body),
            )
            assert tampered_resp.status == 410

            async def failing_get(*args, **kwargs):
                raise RedisError("redis://internal-secret-host:6379/0")

            monkeypatch.setattr(redis_client, "mget", failing_get)
            outage_resp = await client.post(
                "/reply",
                data=tampered_body,
                headers=_reply_headers(key, tampered_body),
            )
            assert outage_resp.status == 503
            payload_text = await outage_resp.text()
            assert await outage_resp.json() == {"status": "storage_unavailable"}
            assert "internal-secret-host" not in payload_text
