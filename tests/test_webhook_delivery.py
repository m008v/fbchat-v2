"""Outbound webhook admission, ownership and reply-token deadlines."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis
import httpx
import pytest
from redis.exceptions import RedisError

from fbchat_v2 import BotMessage, webhook
from fbchat_v2._messaging import _webhook_store
from fbchat_v2.webhook import DELIVERY_HEADER, WebhookAdapter, WebhookRetryPolicy
from test_webhook import _make_ready_bot

pytestmark = pytest.mark.asyncio
_EVENT = BotMessage("beta", 42, "mid", "beta")


@asynccontextmanager
async def _sender(bots, receiver, db=None, *, concurrency=1, max_pending=1024):
    adapter = WebhookAdapter(
        bots,
        endpoint="https://webhook.example.invalid/receive",
        secret=b"w" * 32,
        redis=db,
        retry_policy=WebhookRetryPolicy(max_concurrency=concurrency, jitter=0),
        token_ttl=30,
        max_pending=max_pending,
    )
    async with (
        adapter,
        httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client,
    ):
        with patch.object(adapter, "_client", client):
            yield adapter


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "lease-lost"])
async def test_waiting_for_a_slot_does_not_claim_or_issue_a_token(cancel):
    alpha, _ = _make_ready_bot("alpha", "UNUSED_ALPHA")
    beta, _ = _make_ready_bot("beta", "UNUSED_BETA")
    standby, _ = _make_ready_bot("beta", "UNUSED_STANDBY")
    started, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    posts = []

    async def receiver(request):
        account = json.loads(request.content)["account"]
        posts.append(account)
        if account == "alpha":
            started.set()
            await release.wait()
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender([alpha, beta], receiver, db) as active,
        _sender(standby, receiver, db) as replacement,
    ):
        slots = active._forward_semaphore
        acquire = slots.acquire

        async def observe_acquire():
            if slots.locked():
                waiting.set()
            return await acquire()

        with patch.object(slots, "acquire", observe_acquire):
            first = asyncio.create_task(
                active._forward(BotMessage("alpha", 42, "first", "alpha"))
            )
            await asyncio.wait_for(started.wait(), 2)
            queued = asyncio.create_task(active._forward(_EVENT))
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                assert not await db.exists(
                    active._redis_store._dedup_key("beta", "mid")
                )
                assert len(await db.keys("*:webhook:token:*")) == 1
                beta._lease_deadline = time.monotonic() - 1
                if cancel:
                    queued.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await queued
                await replacement._forward(_EVENT)
                assert posts == ["alpha", "beta"]
            finally:
                release.set()
                if not cancel:
                    await queued
                if not queued.done():
                    queued.cancel()
                await asyncio.gather(first, queued, return_exceptions=True)
            assert posts == ["alpha", "beta"]


@pytest.mark.parametrize("stage", ["claim", "token"])
@pytest.mark.parametrize("interruption", ["cancel", "lost-ack", "cancel-at-ack"])
async def test_interrupted_redis_write_before_post_allows_redelivery(
    stage, interruption
):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    committed = asyncio.Event()
    posts = []

    def receiver(request):
        posts.append(request)
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db) as adapter,
    ):
        key = adapter._redis_store._dedup_key("beta", "mid")
        owner, name = (
            (db, "set") if stage == "claim" else (type(db.pipeline()), "execute")
        )
        write = getattr(owner, name)

        async def interrupt(*args, **kwargs):
            target = (
                args[0] == key
                if stage == "claim"
                else any(
                    cmd[0] == "SET" and ":webhook:token:" in cmd[1]
                    for cmd, _ in args[0].command_stack
                )
            )
            result = await write(*args, **kwargs)
            if target:
                committed.set()
                if interruption == "cancel-at-ack":
                    asyncio.get_running_loop().call_soon(task.cancel)
                elif interruption == "cancel":
                    await asyncio.Event().wait()
                else:
                    raise RedisError("lost reply")
            return result

        with patch.object(owner, name, interrupt):
            task = asyncio.create_task(adapter._forward(_EVENT))
            await asyncio.wait_for(committed.wait(), 2)
            if interruption == "lost-ack":
                await task
                assert bot.metrics.snapshot().webhook_failures == 1
            else:
                if interruption == "cancel":
                    task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
        assert not posts
        assert not await db.exists(key)
        assert not await db.keys("*:webhook:token:*")
        await adapter._forward(_EVENT)
        assert len(posts) == 1


async def test_repeated_cancellation_cannot_delete_a_newer_redis_claim():
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    claimed, removing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait_for_token(*args, **kwargs):
        claimed.set()
        await asyncio.Event().wait()

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, lambda _: pytest.fail("unexpected POST"), db) as adapter,
    ):
        store = adapter._redis_store
        key = store._dedup_key("beta", "mid")
        pipeline = type(db.pipeline())
        execute = pipeline.execute

        async def before_exec(pipe, *args, **kwargs):
            if any(cmd[:2] == ("DEL", key) for cmd, _ in pipe.command_stack):
                removing.set()
                await release.wait()
            return await execute(pipe, *args, **kwargs)

        with (
            patch.object(store, "issue_token", wait_for_token),
            patch.object(pipeline, "execute", before_exec),
        ):
            task = asyncio.create_task(adapter._forward(_EVENT))
            await asyncio.wait_for(claimed.wait(), 2)
            task.cancel()
            try:
                await asyncio.wait_for(removing.wait(), 2)
                # Another worker acquires the key between WATCH and EXEC.
                await db.set(key, b"new-owner", ex=30)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
        assert await db.get(key) == b"new-owner"


@pytest.mark.parametrize("redis", [False, True], ids=["ram", "redis"])
async def test_cancellation_queued_after_issuance_prevents_the_first_post(redis):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    posts = []

    def receiver(request):
        posts.append(request)
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db if redis else None) as adapter,
    ):
        store = adapter._redis_store if redis else adapter._memory_store
        issue = store.issue_token

        def issue_ram(message):
            token = issue(message)
            asyncio.get_running_loop().call_soon(task.cancel)
            return token

        async def issue_redis(message, **kwargs):
            token = await issue(message, **kwargs)
            asyncio.get_running_loop().call_soon(task.cancel)
            return token

        with patch.object(store, "issue_token", issue_redis if redis else issue_ram):
            task = asyncio.create_task(adapter._forward(_EVENT))
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not posts
        assert not adapter._pending
        assert not await db.keys("*:webhook:dedup:*")
        assert not await db.keys("*:webhook:token:*")
        await adapter._forward(_EVENT)
        assert len(posts) == 1


@pytest.mark.parametrize("stage", ["sending", "closing"])
async def test_cancelling_a_post_in_progress_preserves_claim_and_reply_token(stage):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    started = asyncio.Event()
    posts = []

    class WaitForClose(httpx.AsyncByteStream):
        async def aclose(self):
            started.set()
            await asyncio.Event().wait()

    async def receiver(request):
        posts.append(request)
        if len(posts) == 1:
            if stage == "closing":
                return httpx.Response(204, stream=WaitForClose())
            started.set()
            await asyncio.Event().wait()
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db) as adapter,
    ):
        task = asyncio.create_task(adapter._forward(_EVENT))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await adapter._forward(_EVENT)
        assert len(posts) == 1
        token = json.loads(posts[0].content)["reply_token"]
        assert await adapter._redis_store.peek_token(token) is not None


async def test_unexpected_error_after_post_cannot_release_delivery():
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    tokens = []

    def receiver(request):
        tokens.append(json.loads(request.content)["reply_token"])
        raise httpx.DecodingError("bad response", request=request)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db) as adapter,
    ):
        with pytest.raises(httpx.DecodingError):
            await adapter._forward(_EVENT)
        await adapter._forward(_EVENT)
        assert len(tokens) == 1
        assert await adapter._redis_store.peek_token(tokens[0]) is not None


@pytest.mark.parametrize("outcome", ["timeout", "503", "204"])
async def test_cancel_at_http_completion_cannot_start_another_post(outcome):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    tokens = []

    def receiver(request):
        tokens.append(json.loads(request.content)["reply_token"])
        if len(tokens) == 1:
            asyncio.get_running_loop().call_soon(task.cancel)
            if outcome == "timeout":
                raise httpx.ReadTimeout("lost ACK", request=request)
            return httpx.Response(int(outcome))
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db) as adapter,
    ):
        task = asyncio.create_task(adapter._forward(_EVENT))
        with pytest.raises(asyncio.CancelledError):
            await task
        await adapter._forward(_EVENT)
        assert len(tokens) == 1
        if outcome != "503":
            assert await adapter._redis_store.peek_token(tokens[0]) is not None


@pytest.fixture
def clock(monkeypatch):
    # Do not advance the asyncio loop, Redis heartbeat or HTTP timeouts.
    fake = SimpleNamespace(now=0.0, sleeps=[], time=time.time)
    fake.monotonic = lambda: fake.now
    monkeypatch.setattr(webhook, "time", fake)
    monkeypatch.setattr(_webhook_store, "time", fake)
    local_asyncio = SimpleNamespace(**vars(asyncio))
    monkeypatch.setattr(webhook, "asyncio", local_asyncio)

    async def sleep(delay):
        if delay < 1:
            return await asyncio.sleep(delay)
        fake.sleeps.append(delay)
        fake.now += delay

    local_asyncio.sleep = sleep
    return fake


@pytest.mark.parametrize("reason", ["eviction", "consumed"])
async def test_ram_token_must_still_be_available_when_post_starts(clock, reason):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    active, tokens = [], []

    def receiver(request):
        token = json.loads(request.content)["reply_token"]
        tokens.append(token)
        active.append(adapter._memory_store.peek(token) is not None)
        if reason == "consumed" and len(active) == 1:
            return httpx.Response(429, headers={"Retry-After": "15"})
        return httpx.Response(204)

    sleep = webhook.asyncio.sleep

    async def handoff(delay):
        await sleep(delay)
        if reason == "consumed" and delay == 15:
            asyncio.get_running_loop().call_soon(
                adapter._memory_store.consume, tokens[0]
            )

    async with _sender(bot, receiver, concurrency=2, max_pending=1) as adapter:
        with patch.object(webhook.asyncio, "sleep", handoff):
            if reason == "eviction":
                await asyncio.gather(
                    adapter._forward(_EVENT),
                    adapter._forward(BotMessage("beta", 42, "other", "other")),
                )
            else:
                await adapter._forward(_EVENT)
        assert active == [True]
        assert bot.metrics.snapshot().webhook_failures == 1


@pytest.mark.parametrize("reason", ["slow-ack", "expired-key"])
async def test_invalid_token_before_the_first_post_releases_the_claim(clock, reason):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, lambda _: pytest.fail("expired POST"), db) as adapter,
    ):
        store = adapter._redis_store
        issue = store.issue_token

        async def slow_ack(*args, **kwargs):
            token = await issue(*args, **kwargs)
            if reason == "slow-ack":
                clock.now += 30
            else:
                await db.delete(store._token_key(token))
            return token

        with patch.object(store, "issue_token", slow_ack):
            await adapter._forward(_EVENT)
        assert not await db.exists(store._dedup_key("beta", "mid"))
        assert not await db.keys("*:webhook:token:*")
        assert bot.metrics.snapshot().webhook_failures == 1


async def test_no_time_to_retry_preserves_an_ambiguous_post(clock):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    tokens = []

    def receiver(request):
        tokens.append(json.loads(request.content)["reply_token"])
        clock.now = 29.75
        raise httpx.ReadTimeout("no response", request=request)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db) as adapter,
    ):
        await adapter._forward(_EVENT)
        await adapter._forward(_EVENT)
        assert not clock.sleeps
        assert len(tokens) == 1
        assert await adapter._redis_store.peek_token(tokens[0]) is not None
        assert bot.metrics.snapshot().webhook_failures == 1


@pytest.mark.parametrize("redis", [False, True], ids=["ram", "redis"])
@pytest.mark.parametrize(
    ("second_delay", "elapsed", "expected_posts", "expected_sleeps"),
    [
        pytest.param(15, 0, [0, 15], [15], id="at-expiry"),
        pytest.param(14, 0.99, [0, 15.99, 29.99], [15, 14], id="before-expiry"),
        pytest.param(15, 1, [0, 16], [15], id="after-expiry"),
    ],
)
async def test_webhook_retry_must_start_before_original_deadline(
    redis, clock, second_delay, elapsed, expected_posts, expected_sleeps
):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    times, tokens, ids, budgets = [], set(), set(), []

    async def wait_by_clock(operation, *, timeout):
        # The last 10 ms belong to the fake clock, not the Windows event loop.
        budgets.append(timeout)
        return await operation

    def receiver(request):
        times.append(clock.now)
        tokens.add(json.loads(request.content)["reply_token"])
        ids.add(request.headers[DELIVERY_HEADER])
        if len(times) == 3:
            return httpx.Response(204)
        if len(times) == 1:
            clock.now += elapsed
        delay = 15 if len(times) == 1 else second_delay
        return httpx.Response(429, headers={"Retry-After": str(delay)})

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db if redis else None) as adapter,
    ):
        with patch.object(webhook, "_wait_io", wait_by_clock):
            await adapter._forward(_EVENT)
        assert times == pytest.approx(expected_posts)
        assert budgets == pytest.approx([min(8, 30 - t) for t in expected_posts])
        assert clock.sleeps == expected_sleeps
        assert len(tokens) == len(ids) == 1
        metrics = bot.metrics.snapshot()
        assert metrics.webhook_retries == len(times) - 1
        assert metrics.webhook_forwarded == int(len(times) == 3)
        assert metrics.webhook_failures == int(len(times) < 3)


@pytest.mark.parametrize("redis", [False, True], ids=["ram", "redis"])
@pytest.mark.parametrize("reason", ["oversleep", "consumed"])
async def test_retry_rechecks_original_token_after_sleep(redis, reason, clock):
    bot, _ = _make_ready_bot("beta", "UNUSED_BETA")
    tokens = []

    def receiver(request):
        tokens.append(json.loads(request.content)["reply_token"])
        if len(tokens) == 1:
            return httpx.Response(503, headers={"Retry-After": "15"})
        return httpx.Response(204)

    async with (
        FakeRedis(server=FakeServer()) as db,
        _sender(bot, receiver, db if redis else None) as adapter,
    ):
        store = adapter._redis_store
        sleep = webhook.asyncio.sleep
        claim = None
        expiry = None

        async def interrupt(delay):
            nonlocal claim, expiry
            await sleep(delay)
            if delay == 15:
                if reason == "oversleep":
                    clock.now = 30
                elif redis:
                    expiry = await db.pexpiretime(store._token_key(tokens[0]))
                    claim = await store.consume_token(tokens[0])
                    assert claim is not None
                    assert await store.begin_send(tokens[0], claim)
                else:
                    assert adapter._memory_store.consume(tokens[0]) == _EVENT

        with patch.object(webhook.asyncio, "sleep", interrupt):
            await adapter._forward(_EVENT)
        assert len(tokens) == 1
        if redis:
            assert await store.peek_token(tokens[0]) is None
            if claim is not None:
                key = store._token_key(tokens[0])
                assert await db.get(key) == claim.owner.encode("ascii")
                assert 0 < await db.pexpiretime(key) <= expiry
        else:
            assert adapter._memory_store.peek(tokens[0]) is None
        metrics = bot.metrics.snapshot()
        assert metrics.webhook_retries == metrics.webhook_forwarded == 0
        assert metrics.webhook_failures == 1
