from __future__ import annotations

import asyncio
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fakeredis.aioredis import FakeRedis

import main as sample_main
from _core._http import current_account_transport
from _core._metrics import BotMetrics
from _core._storage import EnvSessionStorage
from _messaging import _bot
from _messaging import _bridge_process as rpc
from _messaging import _listening_e2ee as e2ee


@pytest.mark.asyncio
async def test_bot_manager_sends_and_stops_with_one_default_worker_per_bot(monkeypatch):
    actors = {"alpha": "101", "beta": "202"}
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=len(actors)))
    scopes = {}
    bridges = {}
    ready = {name: asyncio.Event() for name in actors}

    async def bootstrap(*, storage):
        actor = actors[storage.env_var]
        scopes[actor] = current_account_transport()
        return {
            "FacebookID": actor,
            "cookieFacebook": f"c_user={actor}; xs=fake; datr=fake; fr=fake",
        }

    class LocalBridge(e2ee._BridgeProcess):
        def _spawn(self):
            self.owner = threading.current_thread()
            self.scope = current_account_transport()
            self.closed = threading.Event()
            return 1

        def connect_client(self, cfg, **kwargs):
            self.actor = cfg["cookies"]["c_user"]
            bridges[self.actor] = self
            self.events.put(
                {
                    "type": "message",
                    "data": {"id": "id", "threadId": 1, "senderId": 9, "text": "ping"},
                }
            )
            return {}

        def start_watchdog(self, **kwargs):
            return None

        def _call_blocking_impl(self, method, params, timeout):
            assert method in {"sendMessage", "sendE2EEMessage"}
            return {"messageId": self.actor, "deliveryStatus": "acknowledged"}

        def close(self):
            self.closed.set()
            self.events.put({"type": "closed"})

    monkeypatch.setattr(_bot, "dataGetHome", bootstrap)
    monkeypatch.setattr(e2ee, "_BridgeProcess", LocalBridge)
    bots = [
        _bot.MessengerBot(name, storage=EnvSessionStorage(name), binary_path="mock")
        for name in actors
    ]

    async def received(message):
        ready[message.account].set()

    for bot in bots:
        bot.on_message(received)
    manager = _bot.BotManager(bots)
    runner = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in ready.values())), 3)
        assert manager.health()["ready"] is True
        assert scopes["101"] is not None and scopes["101"] is not scopes["202"]
        assert all(bridge.scope is scopes[actor] for actor, bridge in bridges.items())
        sent = await asyncio.wait_for(
            asyncio.gather(
                bots[0].send_text(7, "first"), bots[1].send_text("8@msgr", "second")
            ),
            2,
        )
        assert [response["messageId"] for response in sent] == ["101", "202"]
        runner.cancel()
        done, _ = await asyncio.wait({runner}, timeout=2)
        assert runner in done and runner.cancelled()
        assert not manager.health()["ready"]
        assert all(bridge.closed.is_set() for bridge in bridges.values())
        assert all(not bridge.owner.is_alive() for bridge in bridges.values())
    finally:
        # Let a regressed listener exit even if its queued stop could never run.
        for bot in bots:
            if bot._listener is not None:
                bot._listener.stop()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_during_startup_with_saturated_default_pool(
    monkeypatch, mock_dataFB
):
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    release_pool = threading.Event()
    occupied = loop.run_in_executor(None, release_pool.wait)
    starting = asyncio.Event()
    closing = asyncio.Event()
    release_close = threading.Event()
    closed = threading.Event()

    class BlockingBridge:
        def __init__(self, *args, **kwargs):
            pass

        def connect_client(self, *args, **kwargs):
            loop.call_soon_threadsafe(starting.set)
            assert closed.wait(5)
            raise e2ee.BridgeError("closed")

        def close(self):
            loop.call_soon_threadsafe(closing.set)
            assert release_close.wait(5)
            closed.set()

    monkeypatch.setattr(e2ee, "_BridgeProcess", BlockingBridge)
    listener = e2ee.listeningE2EEEvent(mock_dataFB, binary_path="mock")
    worker = asyncio.create_task(listener.connect_mqtt())
    try:
        await asyncio.wait_for(starting.wait(), 2)
        worker.cancel()
        await asyncio.wait_for(closing.wait(), 2)
        worker.cancel()
        await asyncio.sleep(0)
        assert not worker.done() and not closed.is_set()
        release_close.set()
        done, _ = await asyncio.wait({worker}, timeout=2)
        assert worker in done and worker.cancelled()
        assert closed.is_set() and listener._bridge is None
        assert listener.connection_state == "stopped"
    finally:
        release_pool.set()
        release_close.set()
        worker.cancel()
        await asyncio.gather(worker, occupied, return_exceptions=True)


@pytest.fixture
def starting_bridge(monkeypatch):
    closed = threading.Event()
    bridge = Mock(spec=e2ee._BridgeProcess)
    bridge.close.side_effect = closed.set
    factory = Mock(return_value=bridge)
    factory.startup_timeout.return_value = 4.0
    monkeypatch.setattr(e2ee, "_BridgeProcess", factory)
    monkeypatch.setattr(e2ee, "_resolve_binary", lambda: Path("offline-bridge"))
    return bridge, closed


@pytest.mark.asyncio
async def test_sample_bot_cancel_releases_the_only_worker_waiting_for_startup(
    monkeypatch, mock_dataFB, starting_bridge
):
    bridge, closed = starting_bridge
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    connecting = asyncio.Event()
    waiting = asyncio.Event()

    def connect(*args, **kwargs):
        loop.call_soon_threadsafe(connecting.set)
        assert closed.wait(5)
        raise e2ee.BridgeError("bridge stopped during startup")

    bridge.connect_client.side_effect = connect
    bot = sample_main.SimpleBot(mock_dataFB)
    wait = bot.listener.wait_until_connected

    def wait_for_ready(*args, **kwargs):
        loop.call_soon_threadsafe(waiting.set)
        return wait(*args, **kwargs)

    monkeypatch.setattr(bot.listener, "wait_until_connected", wait_for_ready)
    runner = asyncio.create_task(bot.run())
    try:
        await asyncio.wait_for(asyncio.gather(connecting.wait(), waiting.wait()), 2)
        runner.cancel()
        done, _ = await asyncio.wait({runner}, timeout=1)
        assert runner in done and runner.cancelled()
        assert closed.is_set()
        # Cancelling to_thread() alone leaves its worker blocked until timeout.
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 1)
    finally:
        bot.listener.stop()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_terminal_signal_during_handshake_keeps_the_original_startup_error(
    mock_dataFB, starting_bridge
):
    bridge, closed = starting_bridge
    failure = e2ee.BridgeError("authentication failed")

    def reject(*args, **kwargs):
        # The reader can report a disconnect before the connect RPC fails.
        bridge._on_terminal("auth_required")
        closed.wait(0.1)
        raise failure

    bridge.connect_client.side_effect = reject
    with pytest.raises(e2ee.BridgeError) as caught:
        await sample_main.SimpleBot(mock_dataFB).run()
    assert caught.value is failure
    assert closed.is_set()


@pytest.fixture
def local_rpc(monkeypatch):
    """Exercise the real JSON writer, reader, pending table and metrics offline."""
    stdout = Queue()
    child = Mock()
    child.stdout = iter(stdout.get, None)
    child.stderr = io.BytesIO()
    child.poll.return_value = None
    child.stdin.close.side_effect = lambda: stdout.put(None)
    wire = SimpleNamespace(
        requests=[],
        response={"ok": True, "data": {}},
        now=0.0,
        delay=0.0,
        clock_skew=0.0,
    )

    def write(line):
        request = json.loads(bytes(line))
        wire.requests.append(request)
        wire.now += wire.delay
        stdout.put(json.dumps({"id": request["id"], **wire.response}).encode() + b"\n")
        return len(line)

    child.stdin.write.side_effect = write
    monkeypatch.setattr(rpc.subprocess, "Popen", lambda *args, **kwargs: child)
    monkeypatch.setattr(
        rpc,
        "time",
        SimpleNamespace(
            monotonic=lambda: wire.now,
            time=lambda: 1_800_000_000 + wire.now + wire.clock_skew,
        ),
    )
    bridge = e2ee._BridgeProcess(Path("mock"))
    bridge._metrics = BotMetrics()
    try:
        yield bridge, wire
    finally:
        bridge.close()
        bridge._reader.join(timeout=2)
        bridge._writer.join(timeout=2)


@pytest.mark.parametrize(
    "method", ["sendMessage", "sendImage", "sendFile", "sendE2EEMessage"]
)
def test_only_explicit_ack_with_real_id_counts_as_sent(local_rpc, method):
    bridge, wire = local_rpc
    for data in (
        {"messageId": "", "deliveryStatus": "unknown"},
        {"messageId": "client-id", "deliveryStatus": "unknown"},
        {"messageId": "mid.$123456", "timestampMs": 42},
        {"messageId": "  ", "deliveryStatus": "acknowledged"},
    ):
        wire.response = {"ok": True, "data": data}
        assert bridge.call_blocking(method)["deliveryStatus"] == "unknown"
    wire.response = {"ok": False, "error": "rejected"}
    with pytest.raises(e2ee.BridgeError, match="rejected"):
        bridge.call_blocking(method)
    assert bridge._metrics.snapshot().messages_sent == 0
    ack = {"messageId": "server-id", "deliveryStatus": "acknowledged"}
    wire.response = {"ok": True, "data": ack}
    assert bridge.call_blocking(method) == ack
    assert bridge._metrics.snapshot().messages_sent == 1
    assert len(wire.requests) == 6
    assert not bridge._pending


@pytest.mark.asyncio
async def test_listener_e2ee_deadline_precedes_rpc_without_replaying_unknown(local_rpc):
    bridge, wire = local_rpc
    listener = e2ee.listeningE2EEEvent({})
    listener._bridge = bridge
    unknown = {"messageId": "local-id", "deliveryStatus": "unknown"}
    wire.response = {"ok": True, "data": unknown}
    # Go stopped waiting for the ACK after 50s. Simulate extra time returning it.
    wire.delay = 55.0
    assert await listener.send_e2ee_message("7@msgr", "first") == unknown
    assert wire.requests[0]["params"]["deadlineUnixMs"] == 1_800_000_050_000
    assert bridge._timed_out_generation is None
    assert bridge._metrics.snapshot().messages_sent == 0

    wire.delay = 0.0
    params = {"chatJid": "8@msgr", "text": "second"}
    await bridge.call("sendE2EEMessage", params, timeout=10)
    assert wire.requests[1]["params"]["deadlineUnixMs"] == 1_800_000_063_333
    assert params == {"chatJid": "8@msgr", "text": "second"}
    await listener.send_message(9, "regular")
    assert wire.requests[2]["params"] == {"threadId": 9, "text": "regular"}
    assert len(wire.requests) == 3
    assert not bridge._pending


@pytest.mark.parametrize("elapsed, skew", [(56, 0), (56, -56), (0, 56)])
def test_expired_e2ee_send_is_not_written_or_treated_as_a_hung_bridge(
    local_rpc, monkeypatch, elapsed, skew
):
    bridge, wire = local_rpc
    put = bridge._writer_queue.put

    def delay_write(request):
        wire.now += elapsed
        wire.clock_skew += skew
        put(request)

    with monkeypatch.context() as patch:
        patch.setattr(bridge._writer_queue, "put", delay_write)
        with pytest.raises(e2ee.BridgeError, match="deadline"):
            bridge.call_blocking("sendE2EEMessage", {"text": "stale"})
    assert wire.requests == []
    assert not bridge._pending
    assert bridge._timed_out_generation is None
    assert bridge.call_blocking("isConnected") == {}


_NON_MESSAGE_MUTATIONS = (
    "newClient",
    "connect",
    "connectE2EE",
    "sendReaction",
    "sendE2EEReaction",
    "editMessage",
    "editE2EEMessage",
    "unsendMessage",
    "unsendE2EEMessage",
    "sendTypingIndicator",
    "sendE2EETyping",
    "markRead",
)


@pytest.mark.asyncio
async def test_old_listener_never_reuses_permission_after_lease_release_or_restart(
    monkeypatch, mock_dataFB
):
    monkeypatch.setattr(_bot, "dataGetHome", AsyncMock(return_value=mock_dataFB))
    bot = _bot.MessengerBot("alpha", storage=EnvSessionStorage("A"))
    guards = []
    during_runs = []

    async def record_permissions(listener, actor):
        guards.append(listener._send_permitted)
        during_runs.append([guard() for guard in guards])

    monkeypatch.setattr(bot, "_run_listener", record_permissions)
    async with FakeRedis() as redis:
        manager = _bot.BotManager([bot], redis=redis)
        await asyncio.wait_for(manager.run(), 3)
        assert bot._lease_deadline is None
        after_release = guards[0]()
        await asyncio.wait_for(manager.run(), 3)
    assert during_runs == [[True], [False, True]]
    assert not after_release
    assert not any(guard() for guard in guards)


@pytest.mark.asyncio
async def test_bot_mutations_recheck_lease_after_waiting_for_executor(
    local_rpc, monkeypatch, mock_dataFB
):
    bridge, wire = local_rpc
    monkeypatch.setattr(_bot, "dataGetHome", AsyncMock(return_value=mock_dataFB))
    monkeypatch.setattr(e2ee, "_BridgeProcess", Mock(return_value=bridge))
    monkeypatch.setattr(bridge, "connect_client", Mock())
    monkeypatch.setattr(bridge, "start_watchdog", Mock())
    bot = _bot.MessengerBot("alpha", storage=EnvSessionStorage("A"), binary_path="mock")
    bot._lease_deadline = _bot.time.monotonic() + 30
    ready = asyncio.Event()

    @bot.on_message
    async def received(message):
        ready.set()

    bridge.events.put(
        {
            "type": "message",
            "data": {"id": "id", "threadId": 1, "senderId": 9, "text": "ping"},
        }
    )
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    release = threading.Event()
    runner = asyncio.create_task(bot.run())
    try:
        await asyncio.wait_for(ready.wait(), 3)
        assert bot.ready
        occupied = loop.run_in_executor(None, release.wait, 5)
        submit = Mock(wraps=pool.submit)
        monkeypatch.setattr(pool, "submit", submit)
        commands = [
            bot.send_text(7, "hello"),
            bot.send_text("7@msgr", "hello"),
            bot.react(7, "mid", "👍"),
            bot.react("7@msgr", "mid", "👍", sender_jid="8@msgr"),
            bot.edit_message(7, "mid", "new"),
            bot.edit_message("7@msgr", "mid", "new"),
            bot.unsend_message(7, "mid"),
            bot.unsend_message("7@msgr", "mid"),
            bot.send_typing(7),
            bot.send_typing("7@msgr"),
            bot.mark_read(7, 42),
        ]
        pending = asyncio.gather(*commands, return_exceptions=True)
        await asyncio.sleep(0)
        assert submit.call_count == len(commands) and not occupied.done()
        bot._lease_deadline = 0.0
        release.set()
        results = await asyncio.wait_for(pending, 3)
        assert await occupied
        assert wire.requests == []
        assert not bridge._pending
        assert bot.metrics.snapshot().rpc_count == 0
        assert bot.metrics.snapshot().messages_sent == 0
        for error in results:
            assert isinstance(error, e2ee.BridgeError) and "lease" in str(error)
    finally:
        release.set()
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.parametrize(
    "method",
    [
        *_NON_MESSAGE_MUTATIONS,
        "sendMessage",
        "sendImage",
        "sendFile",
        "sendE2EEMessage",
        "sendE2EESticker",
        "sendE2EEVideo",
        "sendE2EEDocument",
        "sendE2EEAudio",
        "sendE2EEImage",
    ],
)
def test_lease_lost_after_enqueue_skips_write_but_allows_disconnect(
    local_rpc, monkeypatch, method
):
    bridge, wire = local_rpc
    permitted = threading.Event()
    permitted.set()
    bridge._send_permitted = permitted.is_set
    enqueued = threading.Event()
    put = bridge._writer_queue.put

    def observe_enqueue(request):
        put(request)
        enqueued.set()

    monkeypatch.setattr(bridge._writer_queue, "put", observe_enqueue)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with bridge._write_lock:
            pending = pool.submit(bridge.call_blocking, method, timeout=3)
            assert enqueued.wait(2)
            permitted.clear()
        with pytest.raises(e2ee.BridgeError, match="lease"):
            pending.result(timeout=4)
    assert wire.requests == []
    assert not bridge._pending
    assert bridge._timed_out_generation is None
    assert bridge._metrics.snapshot().messages_sent == 0
    assert bridge.call_blocking("disconnect", timeout=2) == {}
    assert [request["method"] for request in wire.requests] == ["disconnect"]


@pytest.mark.parametrize("stalled", [0, None, -1])
@pytest.mark.parametrize("partial", [False, True])
def test_pipe_without_write_progress_taints_generation(local_rpc, stalled, partial):
    bridge, _ = local_rpc
    write = bridge._proc.stdin.write
    write.side_effect = [7, stalled] if partial else [stalled]

    with pytest.raises(e2ee.BridgeError, match="zero bytes") as raised:
        bridge.call_blocking("sendMessage", timeout=2)

    assert isinstance(raised.value.__cause__, BrokenPipeError)
    assert e2ee._classify_bridge_connection_error(raised.value) == "network"
    assert bridge._timed_out_generation == bridge._generation
    assert not bridge._pending
    assert bridge._metrics.snapshot().messages_sent == 0
    with pytest.raises(e2ee.BridgeError, match="recovering"):
        bridge.call_blocking("hello", timeout=2)
    assert write.call_count == (2 if partial else 1)


def test_lease_loss_during_short_write_finishes_only_the_started_line(
    local_rpc, monkeypatch
):
    bridge, wire = local_rpc
    permitted = threading.Event()
    permitted.set()
    bridge._send_permitted = permitted.is_set
    write = bridge._proc.stdin.write
    accept_line = write.side_effect
    prefix = bytearray()

    def short_write(line):
        if not prefix:
            prefix.extend(line[:7])
            permitted.clear()
            return len(prefix)
        accept_line(prefix + bytes(line))
        return len(line)

    with monkeypatch.context() as patch:
        patch.setattr(write, "side_effect", short_write)
        assert bridge.call_blocking("markRead", timeout=2) == {}
    with pytest.raises(e2ee.BridgeError, match="lease"):
        bridge.call_blocking("markRead", timeout=2)
    assert bridge.call_blocking("disconnect", timeout=2) == {}
    assert [request["method"] for request in wire.requests] == [
        "markRead",
        "disconnect",
    ]
    assert not bridge._pending


@pytest.mark.parametrize("method", _NON_MESSAGE_MUTATIONS)
def test_successful_mutation_with_a_message_id_is_not_a_sent_message(local_rpc, method):
    bridge, wire = local_rpc
    bridge._send_permitted = lambda: True
    ack = {"messageId": "mid", "deliveryStatus": "acknowledged"}
    wire.response = {"ok": True, "data": ack}
    assert bridge.call_blocking(method, timeout=2) == ack
    assert bridge._metrics.snapshot().messages_sent == 0
    assert [request["method"] for request in wire.requests] == [method]
