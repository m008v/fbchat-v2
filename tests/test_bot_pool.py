from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis

from fbchat_v2 import BotManager, BotMetrics, EnvSessionStorage, MessengerBot
from fbchat_v2._core._http import current_account_transport
from fbchat_v2._messaging import _bot
from fbchat_v2._messaging._listening_e2ee import BridgeError, _BridgeProcess


@pytest.mark.asyncio
async def test_bot_manager_keeps_account_transports_and_replies_separate(monkeypatch):
    scopes = {}
    calls = []
    replied = asyncio.Event()

    async def bootstrap(*, storage):
        scopes[storage.env_var] = current_account_transport()
        return {"FacebookID": "2" if storage.env_var == "DEMO_A" else "3"}

    class Listener:
        def __init__(self, session, *, proxy, metrics, **kwargs):
            self.actor = session["FacebookID"]
            self.proxy = proxy
            self.metrics = metrics

        def on_message(self, handler):
            self.handler = handler

        async def connect_mqtt(self):
            self.metrics._connection_changed("connected")
            for sender in (int(self.actor), 7):
                self.handler(
                    {
                        "type": "message",
                        "data": {
                            "senderId": sender,
                            "threadId": 10,
                            "id": "msg",
                            "text": "hello",
                        },
                    }
                )
            await asyncio.Event().wait()

        async def send_message(self, thread, text, reply):
            calls.append((self.actor, self.proxy, thread, text, reply))
            if len(calls) == 2:
                replied.set()
            return {"messageId": "reply"}

    monkeypatch.setattr(_bot, "dataGetHome", bootstrap)
    monkeypatch.setattr(_bot, "listeningE2EEEvent", Listener)
    first = MessengerBot(
        "alpha", storage=EnvSessionStorage("DEMO_A"), proxy="127.0.0.1:9101"
    )
    second = MessengerBot(
        "beta", storage=EnvSessionStorage("DEMO_B"), proxy="127.0.0.1:9102"
    )
    for bot in (first, second):

        async def handle(message, bot=bot):
            await bot.reply(message, "pong")

        bot.on_message(handle)
    manager = BotManager([first, second])
    runner = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(replied.wait(), 2)
        assert scopes["DEMO_A"] is not None
        assert scopes["DEMO_B"] is not scopes["DEMO_A"]
        assert sorted(calls) == [
            ("2", "http://127.0.0.1:9101", 10, "pong", "msg"),
            ("3", "http://127.0.0.1:9102", 10, "pong", "msg"),
        ]
        assert manager.health()["ready"] is True
    finally:
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner
    assert not first.ready and not second.ready
    assert manager.health()["ready"] is False


def test_account_shards_are_disjoint_and_reject_shared_storage():
    bots = [
        MessengerBot(f"bot{index}", storage=EnvSessionStorage(f"DEMO_{index}"))
        for index in range(12)
    ]
    shards = [BotManager(bots, shard_index=index, shard_count=3) for index in range(3)]
    assignments = [name for manager in shards for name in manager.health()["accounts"]]
    assert sorted(assignments) == sorted(bot.name for bot in bots)
    with pytest.raises(ValueError, match="kho phiên"):
        BotManager(
            [bots[0], MessengerBot("another", storage=EnvSessionStorage("DEMO_0"))]
        )


@pytest.mark.asyncio
async def test_redis_lease_is_exclusive_and_old_owner_cannot_release_new_lease(
    monkeypatch,
):
    monkeypatch.setattr(_bot, "_LEASE_SECONDS", 3)
    monkeypatch.setattr(_bot, "_REDIS_TIMEOUT", 0.2)
    owner_started, owner_stopped = asyncio.Event(), asyncio.Event()
    first = MessengerBot("alpha", storage=EnvSessionStorage("DEMO_A"))
    second = MessengerBot("alpha", storage=EnvSessionStorage("DEMO_B"))

    async def run_owner():
        owner_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert not first._lease_valid()
            owner_stopped.set()

    monkeypatch.setattr(first, "run", run_owner)
    other = AsyncMock()
    monkeypatch.setattr(second, "run", other)
    server = FakeServer()
    async with FakeRedis(server=server) as redis_a, FakeRedis(server=server) as redis_b:
        key = "fbchat:account-lease:alpha"
        runner = asyncio.create_task(BotManager([first], redis=redis_a).run())
        await asyncio.wait_for(owner_started.wait(), 2)
        standby = asyncio.create_task(BotManager([second], redis=redis_b).run())
        try:
            await asyncio.sleep(0.25)
            other.assert_not_awaited()
            assert second.metrics.snapshot().connection_state == "standby"
            await redis_b.set(key, "new-owner", ex=10)
            await asyncio.wait_for(runner, 3)
            assert owner_stopped.is_set()
            assert first.metrics.snapshot().connection_state == "lease_lost"
            assert await redis_a.get(key) == b"new-owner"
        finally:
            for task in (runner, standby):
                task.cancel()
            await asyncio.gather(runner, standby, return_exceptions=True)


def test_rpc_observer_counts_acknowledgement_latency_and_drops(
    tmp_path: Path, monkeypatch
):
    stub = tmp_path / "bridge.py"
    stub.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    delivery = 'unknown' if (req.get('params') or {}).get('unknown') else 'acknowledged'\n"
        "    print(json.dumps({'id': req['id'], 'ok': True, 'data': "
        "{'messageId': 'private-id', 'deliveryStatus': delivery}}), flush=True)\n",
        encoding="utf-8",
    )
    events = []
    metrics = BotMetrics(hook=events.append)
    monkeypatch.setattr(_BridgeProcess, "MAX_EVENT_QUEUE_SIZE", 1)
    bridge = _BridgeProcess(stub, command=[sys.executable, "-u", str(stub)])
    bridge._metrics = metrics
    try:
        bridge.call_blocking("sendMessage", {"text": "private text"})
        bridge.call_blocking("sendMessage", {"unknown": True})
        bridge._enqueue_event({"type": "message", "data": {"text": "private message"}})
        bridge._enqueue_event({"type": "message", "data": {"text": "another message"}})
        bridge._send_permitted = lambda: False
        with pytest.raises(BridgeError, match="lease"):
            bridge.call_blocking("sendMessage")
        snapshot = metrics.snapshot()
        assert (
            snapshot.messages_sent,
            snapshot.rpc_count,
            snapshot.dropped_events,
        ) == (1, 2, 1)
        assert snapshot.rpc_seconds > 0
        assert "private" not in repr(events)
        assert json.dumps([point.name for point in events]).count("rpc.duration") == 2
    finally:
        bridge.close()
