"""Exercise signed HTTP replies across a stateless ingress and a Redis worker."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import json
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from fakeredis.aioredis import FakeRedis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, WatchError

from _webhook_redis import webhook_redis_clients
from fbchat_v2 import BotMessage
from fbchat_v2._messaging._webhook_store import WebhookStoreUnavailableError
from fbchat_v2.webhook import WebhookAdapter, WebhookRetryPolicy
from test_webhook import _make_ready_bot, _reply_headers

pytestmark = pytest.mark.asyncio
_SECRET = b"r" * 32
_ACK = (200, "acknowledged")
_USED = (410, "reply_expired")


@dataclass
class _Relay:
    worker: WebhookAdapter
    ingress: WebhookAdapter
    worker_db: FakeRedis
    ingress_db: FakeRedis
    client: TestClient
    tokens: list[str]
    pending: list[asyncio.Task] = field(default_factory=list)

    @property
    def store(self):
        assert self.worker._redis_store is not None
        return self.worker._redis_store

    async def issue(self, account, message_id):
        await self.worker._forward(BotMessage(account, 42, message_id, "hello"))
        return self.tokens.pop()

    async def reply(self, token, text="reply"):
        body = json.dumps({"reply_token": token, "text": text}).encode()
        async with self.client.post(
            "/reply", data=body, headers=_reply_headers(_SECRET, body)
        ) as response:
            return response.status, (await response.json())["status"]

    async def enqueue(self, token, text):
        # Redis starts waiting for the result only after RPUSH has completed.
        waiting = asyncio.Event()
        pop = self.ingress_db.blpop

        async def observe(*args, **kwargs):
            waiting.set()
            return await pop(*args, **kwargs)

        with patch.object(self.ingress_db, "blpop", observe):
            task = asyncio.create_task(self.reply(token, text))
            self.pending.append(task)
            await asyncio.wait_for(waiting.wait(), 2)
        return task

    async def wait_ready(self, account):
        key = self.store._ready_key(account)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2
        while not await self.ingress_db.exists(key):
            assert loop.time() < deadline, f"No ready heartbeat for {account}"
            await asyncio.sleep(0.01)


@asynccontextmanager
async def _cluster(*bots, timeout=3, concurrency=32, max_pending=1024):
    tokens = []

    async def collect(request):
        tokens.append((await request.json())["reply_token"])
        return web.Response(status=204)

    async with webhook_redis_clients(2) as (worker_db, ingress_db):
        app = web.Application()
        app.router.add_post("/event", collect)
        ingress = WebhookAdapter(
            (),
            endpoint="https://unused.invalid/event",
            secret=_SECRET,
            redis=ingress_db,
            relay_timeout=timeout,
            max_pending=max_pending,
        )
        ingress.attach(app)
        async with TestClient(TestServer(app)) as client:
            worker = WebhookAdapter(
                bots,
                endpoint=str(client.make_url("/event")),
                secret=_SECRET,
                redis=worker_db,
                retry_policy=WebhookRetryPolicy(max_concurrency=concurrency),
            )
            relay = _Relay(worker, ingress, worker_db, ingress_db, client, tokens)
            try:
                yield relay
            finally:
                for task in relay.pending:
                    task.cancel()
                await asyncio.gather(*relay.pending, return_exceptions=True)


class _BlockedReply:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopped = asyncio.Event()

    async def send(self, message, text):
        self.started.set()
        try:
            await self.release.wait()
            return {"messageId": "ack"}
        finally:
            self.stopped.set()


@pytest.mark.parametrize("after_claim", [False, True], ids=["after-pop", "after-claim"])
async def test_remote_worker_loses_readiness_before_send_preserves_token(after_claim):
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay:
        target, method = (
            (relay.store, "consume_token")
            if after_claim
            else (relay.worker_db, "blpop")
        )
        original = getattr(target, method)
        disconnected = asyncio.Event()

        async def disconnect_once(*args, **kwargs):
            item = await original(*args, **kwargs)
            if item is not None and not disconnected.is_set():
                bot.metrics._connection_changed("reconnecting", 1)
                disconnected.set()
            return item

        with patch.object(target, method, disconnect_once):
            async with relay.worker:
                token = await relay.issue("alpha", "mid-reconnect")
                key = relay.store._token_key(token)
                # A restored token must keep its original, shortened deadline.
                assert await relay.ingress_db.pexpire(key, 30_000)
                expires_at = await relay.ingress_db.pexpiretime(key)
                assert await relay.reply(token) == (503, "not_ready")
                assert disconnected.is_set()
                sent.assert_not_awaited()
                assert 0 < await relay.ingress_db.pexpiretime(key) <= expires_at

                await relay.ingress_db.delete(relay.store._ready_key("alpha"))
                bot.metrics._connection_changed("connected")
                await relay.wait_ready("alpha")
                assert await relay.reply(token) == _ACK
                assert await relay.reply(token) == _USED
                sent.assert_awaited_once()


async def test_redis_enqueue_failure_preserves_token():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "mid-queue")
        pipe = relay.ingress_db.pipeline(transaction=True)
        failed = AsyncMock(side_effect=RedisError("queue unavailable"))
        with (
            patch.object(relay.ingress_db, "pipeline", return_value=pipe),
            patch.object(pipe, "rpush", wraps=pipe.rpush) as push,
            patch.object(pipe, "execute", failed),
        ):
            assert await relay.reply(token) == (503, "storage_unavailable")
        assert push.call_args.args[0] == relay.store._outbox_key("alpha")
        failed.assert_awaited_once()
        sent.assert_not_awaited()
        assert await relay.reply(token) == _ACK
        assert await relay.reply(token) == _USED
        sent.assert_awaited_once()


@pytest.mark.parametrize("local", [False, True], ids=["queued", "already-popped"])
async def test_enqueue_lost_ack_does_not_leave_a_sendable_job(local):
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    blocked = _BlockedReply()
    sent.side_effect = blocked.send
    async with _cluster(bot) as relay, relay.worker:
        first_token = await relay.issue("alpha", "busy")
        if local:
            first = asyncio.create_task(
                relay.worker._redis_reply(bot, first_token, "running")
            )
            relay.pending.append(first)
        else:
            first = await relay.enqueue(first_token, "running")
        try:
            await asyncio.wait_for(blocked.started.wait(), 2)
            token = await relay.issue("alpha", "pending")
            pipe = relay.ingress_db.pipeline(transaction=True)
            execute = pipe.execute
            picked = asyncio.Event()
            run = relay.worker._run_relay_job

            async def notice(job):
                picked.set()
                await run(job)

            async def lose_ack():
                await execute()
                if local:
                    await asyncio.wait_for(picked.wait(), 2)
                raise RedisError("lost enqueue response")

            with (
                patch.object(relay.worker, "_run_relay_job", notice),
                patch.object(relay.ingress_db, "pipeline", return_value=pipe),
                patch.object(pipe, "execute", lose_ack),
            ):
                assert await relay.reply(token, "stale") == (503, "storage_unavailable")
        finally:
            blocked.release.set()
        assert (await first)[0] == 200
        assert await relay.reply(token, "fresh") == _ACK
        assert [call.args[1] for call in sent.await_args_list] == ["running", "fresh"]


@pytest.mark.parametrize("stage", ["peek", "watch", "get"])
async def test_cancel_at_redis_read_cannot_start_a_send(stage):
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "cancel-read")
        key = relay.store._token_key(token)
        owner = relay.worker_db if stage == "peek" else type(relay.worker_db.pipeline())
        method = "mget" if stage == "peek" else stage
        read = getattr(owner, method)

        async def interrupt(*args, **kwargs):
            value = await read(*args, **kwargs)
            if key in args:
                asyncio.get_running_loop().call_soon(task.cancel)
            return value

        async def attempt():
            assert await relay.store.peek_token(token) is not None
            return await relay.worker._redis_reply(bot, token, "cancelled")

        with patch.object(owner, method, interrupt):
            task = asyncio.create_task(attempt())
            with pytest.raises(asyncio.CancelledError):
                await task
        sent.assert_not_awaited()
        assert await relay.reply(token, "fresh") == _ACK
        sent.assert_awaited_once()


async def test_cancel_during_ingress_cleanup_removes_pending_request():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "cancel-cleanup")
        store = relay.ingress._redis_store
        assert store is not None
        started, release = asyncio.Event(), asyncio.Event()
        delete = relay.ingress_db.delete
        waiting = asyncio.Event()
        pop = relay.ingress_db.blpop

        async def observe(*args, **kwargs):
            waiting.set()
            return await pop(*args, **kwargs)

        async def blocked(*args):
            started.set()
            await release.wait()
            return await delete(*args)

        async with relay.worker._reply_locks["alpha"]:
            with (
                patch.object(relay.ingress_db, "blpop", observe),
                patch.object(relay.ingress_db, "delete", blocked),
            ):
                task = asyncio.create_task(store.relay_reply("alpha", token, "stale"))
                relay.pending.append(task)
                await asyncio.wait_for(waiting.wait(), 2)
                task.cancel()
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
            assert not await relay.worker_db.keys("*:webhook:req:*")
        assert await relay.reply(token, "fresh") == _ACK
        assert [call.args[1] for call in sent.await_args_list] == ["fresh"]


@pytest.mark.parametrize("phase", ["reserve", "begin-send"])
@pytest.mark.parametrize(
    "mode", ["lost-ack", "watch-disconnect", "cancel", "cancel-at-ack"]
)
async def test_interrupted_redis_claim_restores_only_unattempted_reply(mode, phase):
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "interrupted")
        key = relay.store._token_key(token)
        expiry = await relay.worker_db.pexpiretime(key)
        pipeline = type(relay.worker_db.pipeline())
        execute = pipeline.execute
        committed = asyncio.Event()

        async def interrupt_claim(pipe, *args, **kwargs):
            target = relay.store._reservation_key(token) if phase == "reserve" else key
            claiming = any(cmd[:2] == ("SET", target) for cmd, _ in pipe.command_stack)
            result = await execute(pipe, *args, **kwargs)
            if claiming and not committed.is_set():
                committed.set()
                if mode == "cancel-at-ack":
                    asyncio.get_running_loop().call_soon(task.cancel)
                    return result
                if mode == "cancel":
                    await asyncio.Event().wait()
                if mode == "watch-disconnect":
                    raise WatchError("connection lost") from RedisConnectionError()
                raise asyncio.TimeoutError
            return result

        with patch.object(pipeline, "execute", interrupt_claim):
            task = asyncio.create_task(relay.worker._redis_reply(bot, token, "reply"))
            await asyncio.wait_for(committed.wait(), 2)
            if mode == "cancel":
                task.cancel()
            if mode.startswith("cancel"):
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(WebhookStoreUnavailableError):
                    await task
        assert 0 < await relay.worker_db.pexpiretime(key) <= expiry
        sent.assert_not_awaited()
        assert await relay.reply(token) == _ACK
        assert await relay.reply(token) == _USED
        sent.assert_awaited_once()


@pytest.mark.parametrize("after_commit", [False, True])
async def test_redis_cleanup_outage_cannot_mask_reply_cancellation(after_commit):
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "cancel-outage")
        ready = asyncio.Event()
        commit = relay.store.begin_send

        async def paused(*args):
            if after_commit:
                assert await commit(*args)
            ready.set()
            await asyncio.Event().wait()

        with (
            patch.object(relay.store, "begin_send", paused),
            patch.object(
                relay.store,
                "_restore_if_owner",
                side_effect=WebhookStoreUnavailableError,
            ),
        ):
            task = asyncio.create_task(relay.worker._redis_reply(bot, token, "stop"))
            relay.pending.append(task)
            await asyncio.wait_for(ready.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert task.cancelled()
        sent.assert_not_awaited()
        if after_commit:
            assert await relay.reply(token) == _USED


async def test_outbox_does_not_retry_watch_error_after_lost_exec_response():
    async with _cluster(max_pending=2) as relay:
        store = relay.ingress._redis_store
        queue = store._outbox_key("alpha")
        pipeline = type(relay.ingress_db.pipeline())
        execute = pipeline.execute
        enqueues = []

        async def lose_ack(pipe):
            adding = any(cmd[:2] == ("RPUSH", queue) for cmd, _ in pipe.command_stack)
            result = await execute(pipe)
            if adding:
                enqueues.append(await relay.ingress_db.llen(queue))
                if len(enqueues) == 1:
                    raise WatchError("connection lost") from RedisConnectionError()
            return result

        with patch.object(pipeline, "execute", lose_ack):
            with pytest.raises(WebhookStoreUnavailableError):
                await store.relay_reply("alpha", "x" * 32, "lost response")
        assert enqueues == [1]
        assert not await relay.ingress_db.exists(queue)
        assert not await relay.ingress_db.keys("*:webhook:req:*")


async def test_cancel_during_restore_joins_cleanup_before_returning():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        token = await relay.issue("alpha", "rollback")
        claim = await relay.store.consume_token(token)
        assert claim is not None
        started, release = asyncio.Event(), asyncio.Event()
        restore = relay.store._restore_if_owner

        async def blocked(*args):
            started.set()
            await release.wait()
            await restore(*args)

        with patch.object(relay.store, "_restore_if_owner", blocked):
            task = asyncio.create_task(relay.store.restore_unsent(token, claim))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        assert await relay.reply(token) == _ACK
        sent.assert_awaited_once()


async def test_saturated_relay_rotates_account_priority():
    alpha, send_a = _make_ready_bot("alpha", "UNUSED_ALPHA")
    beta, send_b = _make_ready_bot("beta", "UNUSED_BETA")
    gamma, send_c = _make_ready_bot("gamma", "UNUSED_GAMMA")
    busy_a, busy_b = _BlockedReply(), _BlockedReply()
    send_a.side_effect = busy_a.send
    send_b.side_effect = busy_b.send
    order = []

    async def record(message, text):
        order.append(message.account)
        return {"messageId": "ack"}

    async with _cluster(alpha, beta, gamma, concurrency=2) as relay, relay.worker:
        tokens = [
            await relay.issue(name, f"m-{i}")
            for i, name in enumerate(("alpha", "beta", "gamma", "alpha"))
        ]
        try:
            first = await relay.enqueue(tokens[0], "a0")
            await asyncio.wait_for(busy_a.started.wait(), 2)
            second = await relay.enqueue(tokens[1], "b0")
            await asyncio.wait_for(busy_b.started.wait(), 2)
            send_a.side_effect = send_c.side_effect = record
            third = await relay.enqueue(tokens[2], "c0")
            fourth = await relay.enqueue(tokens[3], "a1")
            send_c.assert_not_awaited()
            busy_a.release.set()
            assert await asyncio.gather(first, third, fourth) == [_ACK] * 3
            assert order == ["gamma", "alpha"]
        finally:
            busy_a.release.set()
            busy_b.release.set()
        assert await second == _ACK


async def test_blocked_account_keeps_fifo_without_blocking_another_account():
    alpha, sent_alpha = _make_ready_bot("alpha", "UNUSED_ALPHA")
    beta, sent_beta = _make_ready_bot("beta", "UNUSED_BETA")
    blocked = _BlockedReply()
    sent_alpha.side_effect = blocked.send
    async with _cluster(alpha, beta) as relay, relay.worker:
        tokens = [await relay.issue("alpha", f"a-{i}") for i in range(3)]
        beta_token = await relay.issue("beta", "b-1")
        first = await relay.enqueue(tokens[0], "first")
        try:
            await asyncio.wait_for(blocked.started.wait(), 2)
            second = await relay.enqueue(tokens[1], "second")
            third = await relay.enqueue(tokens[2], "third")
            assert await relay.reply(beta_token) == _ACK
            sent_beta.assert_awaited_once()
            sent_alpha.assert_awaited_once()
        finally:
            blocked.release.set()
        assert await asyncio.gather(first, second, third) == [_ACK] * 3
        assert [call.args[1] for call in sent_alpha.await_args_list] == [
            "first",
            "second",
            "third",
        ]


async def test_worker_renews_presence_while_reply_is_blocked():
    alpha, sent_alpha = _make_ready_bot("alpha", "UNUSED_ALPHA")
    beta, _ = _make_ready_bot("beta", "UNUSED_BETA")
    blocked = _BlockedReply()
    sent_alpha.side_effect = blocked.send
    async with _cluster(alpha, beta) as relay, relay.worker:
        first = await relay.enqueue(await relay.issue("alpha", "slow"), "first")
        try:
            await asyncio.wait_for(blocked.started.wait(), 2)
            # Simulate expiry without waiting for the full Redis TTL.
            key = relay.store._ready_key("beta")
            assert await relay.ingress_db.delete(key) == 1
            await relay.wait_ready("beta")
            assert not blocked.stopped.is_set()
        finally:
            blocked.release.set()
        assert await first == _ACK


async def test_expired_waiting_job_does_not_consume_token_or_send_late():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    blocked = _BlockedReply()
    sent.side_effect = blocked.send
    async with _cluster(bot, timeout=0.4) as relay, relay.worker:
        first_token = await relay.issue("alpha", "running")
        waiting_token = await relay.issue("alpha", "waiting")
        first = await relay.enqueue(first_token, "running")
        try:
            await asyncio.wait_for(blocked.started.wait(), 2)
            assert await relay.reply(waiting_token, "stale") == (504, "relay_timeout")
            assert await first == (504, "relay_timeout")
            # A timed-out send can still succeed. Never start another one.
            assert await relay.reply(first_token) == _USED
            sent.assert_awaited_once()
        finally:
            blocked.release.set()
        assert await relay.reply(waiting_token, "fresh") == _ACK
        assert await relay.reply(first_token) == _USED
        assert [call.args[1] for call in sent.await_args_list] == ["running", "fresh"]


async def test_lost_worker_before_send_releases_token_and_fences_old_worker():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot, timeout=0.4) as relay, relay.worker:
        token = await relay.issue("alpha", "worker-crash")
        key = relay.store._token_key(token)
        original_expiry = await relay.worker_db.pexpiretime(key)
        reserved = asyncio.Event()
        resume = asyncio.Event()
        consume = relay.store.consume_token

        async def suspended_worker(*args, **kwargs):
            claim = await consume(*args, **kwargs)
            assert claim is not None
            reserved.set()
            await resume.wait()
            return claim

        with patch.object(relay.store, "consume_token", suspended_worker):
            first = await relay.enqueue(token, "stale")
            try:
                await asyncio.wait_for(reserved.wait(), 2)
                assert await relay.reply(token) == _USED
                assert await first == (504, "relay_timeout")
                assert await relay.store.peek_token(token) is not None
                assert await relay.worker_db.pexpiretime(key) == original_expiry
                sent.assert_not_awaited()
            finally:
                resume.set()
        assert await relay.reply(token, "fresh") == _ACK
        assert await relay.reply(token) == _USED
        sent.assert_awaited_once()
        assert sent.await_args.args[1] == "fresh"


async def test_old_claim_cannot_commit_or_release_a_replacement():
    bot, _ = _make_ready_bot("alpha", "UNUSED_ALPHA")
    async with _cluster(bot) as relay, relay.worker:
        store = relay.store
        token = await relay.issue("alpha", "stale-owner")
        key = store._token_key(token)
        expiry = await relay.worker_db.pexpiretime(key)
        old = await store.consume_token(token)
        assert old is not None
        assert await store.consume_token(token) is None
        await store.revoke_token(token)
        assert await relay.worker_db.get(key) == old.encrypted
        # Model expiry in Redis while the original worker is suspended.
        assert await relay.worker_db.pexpireat(store._reservation_key(token), 1)
        assert not await relay.worker_db.exists(store._reservation_key(token))
        new = await store.consume_token(token)
        assert new is not None and new.owner != old.owner
        assert not await store.begin_send(token, old)
        await store.restore_unsent(token, old)
        assert await store.begin_send(token, new)
        await store.restore_unsent(token, old)
        assert await store.peek_token(token) is None
        assert await relay.worker_db.get(key) == new.owner.encode()
        assert 0 < await relay.worker_db.pexpiretime(key) <= expiry


async def test_ingress_cleanup_invalidates_a_popped_request_even_before_deadline():
    bot, _ = _make_ready_bot("alpha", "UNUSED_ALPHA")
    original_tasks = asyncio.all_tasks()
    async with _cluster(bot) as relay:
        store = relay.ingress._redis_store
        token = await relay.store.issue_token(
            BotMessage("alpha", 42, "unclaimed", "hello"), account_ready=True
        )
        task = asyncio.create_task(store.relay_reply("alpha", token, "cancel"))
        relay.pending.append(task)
        job = await relay.store.pop_relay_job(["alpha"])
        assert job is not None
        claim = await relay.store.consume_token(token, request_id=job.request_id)
        assert claim is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not await relay.store.begin_send(token, claim)
        assert await store.peek_token(token) is not None
        assert not await relay.worker_db.exists(store._reservation_key(token))
    assert not (asyncio.all_tasks() - original_tasks)


async def test_redis_teardown_preserves_blocked_reads_on_another_server():
    async with webhook_redis_clients(1) as (other,):
        async with webhook_redis_clients(1) as (local,):
            waiting = asyncio.create_task(other.blpop("queue", timeout=2))
            assert await local.blpop("queue", timeout=0.05) is None
        await other.rpush("queue", "other-server")
        assert await asyncio.wait_for(waiting, 2) == (b"queue", b"other-server")


async def test_outbox_cap_refuses_overload_and_preserves_live_fifo():
    async with _cluster(max_pending=2) as relay:
        store = relay.ingress._redis_store
        queue = store._outbox_key("alpha")
        # An obsolete ID left behind by an ingress process that died abruptly.
        await relay.ingress_db.rpush(queue, "0" * 32)
        pending = []
        for text in ["first", "second"]:
            waiting = asyncio.Event()
            pop = relay.ingress_db.blpop

            async def observe(*args, **kwargs):
                waiting.set()
                return await pop(*args, **kwargs)

            with patch.object(relay.ingress_db, "blpop", observe):
                task = asyncio.create_task(store.relay_reply("alpha", "x" * 32, text))
                pending.append(task)
                relay.pending.append(task)
                await asyncio.wait_for(waiting.wait(), 2)
        before = await relay.ingress_db.lrange(queue, 0, -1)
        assert len(before) == 2 and b"0" * 32 not in before
        with pytest.raises(WebhookStoreUnavailableError):
            await store.relay_reply("alpha", "z" * 32, "too many")
        assert await relay.ingress_db.lrange(queue, 0, -1) == before
        assert len(await relay.ingress_db.keys("*:webhook:req:*")) == 2
        for text in ["first", "second"]:
            job = await relay.store.pop_relay_job(["alpha"])
            assert job is not None and job.text == text
            await relay.store.push_relay_result(job.request_id, *_ACK)
        assert await asyncio.gather(*pending) == [(200, {"status": _ACK[1]})] * 2
        assert not await relay.ingress_db.exists(queue)


async def test_outbox_removes_expired_and_cancelled_ids_without_a_worker():
    async with _cluster(timeout=0.15) as relay:
        store = relay.ingress._redis_store
        outbox = store._outbox_key("alpha")
        for _ in range(2):
            results = await asyncio.gather(
                *(store.relay_reply("alpha", "x" * 32, str(i)) for i in range(8))
            )
            assert results == [(504, {"status": "relay_timeout"})] * 8
            assert await relay.ingress_db.llen(outbox) == 0
        task = asyncio.create_task(store.relay_reply("alpha", "x" * 32, "cancel"))
        relay.pending.append(task)
        for _ in range(100):
            if await relay.ingress_db.llen(outbox):
                break
            await asyncio.sleep(0.001)
        assert await relay.ingress_db.llen(outbox) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not await relay.ingress_db.exists(outbox)
        assert not await relay.ingress_db.keys("*:webhook:req:*")


async def test_closing_worker_cancels_pending_send_and_releases_presence():
    bot, sent = _make_ready_bot("alpha", "UNUSED_ALPHA")
    blocked = _BlockedReply()
    sent.side_effect = blocked.send
    original_tasks = asyncio.all_tasks()
    async with _cluster(bot, timeout=0.4) as relay:
        async with relay.worker:
            token = await relay.issue("alpha", "shutdown")
            first = await relay.enqueue(token, "running")
            await asyncio.wait_for(blocked.started.wait(), 2)
        assert blocked.stopped.is_set()
        assert not await relay.ingress_db.exists(relay.store._ready_key("alpha"))
        await first
        assert await relay.reply(token) == _USED
    await asyncio.sleep(0)
    assert not (asyncio.all_tasks() - original_tasks)
