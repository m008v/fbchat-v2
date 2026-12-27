from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from _core._session import dataGetHome
from _core._traffic import TransportError
from _core._transport import AccountTransport
from _messaging import _listening
from _messaging._listening import listeningEvent
from _messaging._reconnect import ConnectionFailure, ReconnectPolicy
from _messaging._send import api as SendAPI


def _mqtt_message(body: str) -> SimpleNamespace:
    delta = {
        "body": body,
        "messageMetadata": {"threadKey": {"threadFbId": "thread-1"}},
    }
    return SimpleNamespace(payload=json.dumps({"deltas": [delta]}).encode())


@pytest.mark.asyncio
async def test_cancelled_receive_cannot_steal_a_later_message(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    pending = asyncio.create_task(listener.get_message())
    await asyncio.sleep(0)
    assert not pending.done()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    await listener.disconnect()
    body = {"body": "after cancellation"}
    await asyncio.to_thread(listener._publish_body_results, body)
    assert await listener.get_message(timeout=0) is body
    assert listener.droppedMessages == 0
    assert listener.get_message_blocking() is None
    assert not listener._receivers


@pytest.mark.asyncio
async def test_cancellation_after_notification_leaves_message_for_next_reader(
    mock_dataFB,
):
    listener = listeningEvent(mock_dataFB)
    pending = asyncio.create_task(listener.get_message(timeout=2))
    await asyncio.sleep(0)

    body = {"body": "still queued"}
    listener._publish_body_results(body)
    # Cancel after the wake-up callback, before the reader can resume.
    asyncio.get_running_loop().call_soon(pending.cancel)
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert listener.get_message_blocking() is body
    assert listener.droppedMessages == 0


@pytest.mark.asyncio
async def test_mqtt_callback_wakes_remaining_reader_from_worker_thread(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    first = asyncio.create_task(listener.get_message(timeout=2))
    second = asyncio.create_task(listener.get_message(timeout=2))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    message = _mqtt_message("delivered once")
    await asyncio.to_thread(listener._on_message, Mock(), None, message)
    result = await asyncio.wait_for(second, timeout=1)
    assert result is not None and result["body"] == "delivered once"
    assert listener.messageQueue.empty()
    assert not listener._receivers


@pytest.mark.asyncio
async def test_disconnect_releases_all_waiting_readers(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    readers = [asyncio.create_task(listener.get_message(timeout=2)) for _ in range(2)]
    await asyncio.sleep(0)
    assert all(not reader.done() for reader in readers)
    await listener.disconnect()
    assert await asyncio.wait_for(asyncio.gather(*readers), timeout=1) == [None, None]
    assert not listener._receivers
    assert await asyncio.wait_for(listener.get_message(), timeout=1) is None


@pytest.mark.asyncio
async def test_direct_queue_producer_also_wakes_async_reader(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    reader = asyncio.create_task(listener.get_message())
    await asyncio.sleep(0)
    body = {"body": "direct"}
    await asyncio.to_thread(listener.messageQueue.put_nowait, body)
    assert await asyncio.wait_for(reader, timeout=1) is body
    assert not listener._receivers


@pytest.mark.asyncio
async def test_disconnect_supersedes_an_already_scheduled_wakeup(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    pending = asyncio.create_task(listener.get_message())
    await asyncio.sleep(0)
    listener._publish_body_results({"body": "first"})
    assert listener.get_message_blocking() == {"body": "first"}

    listener.disconnect_blocking()
    later = {"body": "after disconnect"}
    listener._publish_body_results(later)
    assert await asyncio.wait_for(pending, timeout=1) is None
    assert await listener.get_message(timeout=0) is later


@pytest.mark.asyncio
async def test_async_and_blocking_readers_share_one_bounded_queue(mock_dataFB):
    listener = listeningEvent(mock_dataFB, message_queue_maxsize=1)
    reader = asyncio.create_task(listener.get_message(timeout=2))
    await asyncio.sleep(0)
    first = {"body": "taken by blocking reader"}
    listener._publish_body_results(first)
    assert listener.get_message_blocking() is first
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not reader.done()

    newest = {"body": "newest"}
    listener._publish_body_results({"body": "dropped"})
    listener._publish_body_results(newest)
    assert await asyncio.wait_for(reader, timeout=1) is newest
    assert listener.droppedMessages == 1
    assert listener.get_message_blocking() is None


@pytest.mark.parametrize("size", [1, 2, 8, 64])
def test_full_queue_preserves_remaining_messages_when_reader_makes_room(
    mock_dataFB, monkeypatch, capsys, size
):
    listener = listeningEvent(mock_dataFB, message_queue_maxsize=size)
    bodies = [{"body": i} for i in range(size + 1)]
    for body in bodies[:-1]:
        listener._publish_body_results(body)
    put_nowait = listener.messageQueue.put_nowait

    def read_before_eviction(item):
        try:
            put_nowait(item)
        except queue.Full:
            assert listener.get_message_blocking() is bodies[0]
            raise

    monkeypatch.setattr(listener.messageQueue, "put_nowait", read_before_eviction)
    listener._publish_body_results(bodies[-1])
    assert listener.droppedMessages == 0
    assert [listener.get_message_blocking() for _ in range(size)] == bodies[1:]
    assert listener.messageQueue.empty()
    assert not capsys.readouterr().out


def test_real_overflow_replaces_only_oldest_without_leaking_queue_tasks(mock_dataFB):
    listener = listeningEvent(mock_dataFB, message_queue_maxsize=2)
    for i in range(3):
        listener._publish_body_results({"body": i})
    assert listener.droppedMessages == 1
    for i in [1, 2]:
        assert listener.get_message_blocking() == {"body": i}
        listener.messageQueue.task_done()
    assert listener.messageQueue.unfinished_tasks == 0


@pytest.mark.parametrize("timeout", [None, 30])
def test_disconnect_releases_blocking_reader(mock_dataFB, monkeypatch, timeout):
    listener = listeningEvent(mock_dataFB)
    waiting = threading.Event()
    condition = listener._receive_ready
    wait = condition.wait

    def signal_wait(seconds=None):
        waiting.set()
        return wait(seconds)

    monkeypatch.setattr(condition, "wait", signal_wait)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(listener.get_message_blocking, True, timeout)
        try:
            assert waiting.wait(2)
            listener.disconnect_blocking()
            assert reader.result(timeout=1) is None
        finally:
            listener.messageQueue.put_nowait({"body": "after stop"})
    assert listener.get_message_blocking(block=True) == {"body": "after stop"}
    assert listener.get_message_blocking(block=True, timeout=0.1) is None


if sys.version_info >= (3, 13):

    @pytest.mark.asyncio
    @pytest.mark.parametrize("immediate", [True, False])
    async def test_queue_shutdown_releases_pending_readers(
        mock_dataFB, monkeypatch, immediate
    ):
        listener = listeningEvent(mock_dataFB)
        waiting = threading.Event()
        wait = listener._receive_ready.wait

        def signal_wait(seconds=None):
            waiting.set()
            return wait(seconds)

        monkeypatch.setattr(listener._receive_ready, "wait", signal_wait)
        pending = asyncio.create_task(listener.get_message())
        await asyncio.sleep(0)
        with ThreadPoolExecutor(max_workers=1) as pool:
            reader = pool.submit(listener.get_message_blocking, True, 5)
            try:
                assert waiting.wait(2)
                listener.messageQueue.shutdown(immediate)
                with pytest.raises(queue.ShutDown):
                    reader.result(timeout=1)
                with pytest.raises(queue.ShutDown):
                    listener.get_message_blocking()
                assert await asyncio.wait_for(pending, timeout=1) is None
            finally:
                listener.disconnect_blocking()


def test_blocking_reader_cannot_take_message_from_restart(
    reconnecting_listener, monkeypatch
):
    listener = reconnecting_listener
    client = Mock()

    def deliver_and_stop(**kwargs):
        client.on_message(client, None, _mqtt_message("new session"))
        listener.disconnect_blocking()

    client.loop_forever.side_effect = deliver_and_stop
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=client))
    condition = listener._receive_ready

    def restart_before_wakeup(seconds=None):
        # Simulate the waiter reacquiring its lock only after the next run.
        condition.release()
        try:
            listener.disconnect_blocking()
            listener.connect_mqtt_blocking()
        finally:
            condition.acquire()
        return True

    monkeypatch.setattr(condition, "wait", restart_before_wakeup)
    assert listener.get_message_blocking(block=True, timeout=2) is None
    assert listener.get_message_blocking()["body"] == "new session"


def test_blocking_reader_leaves_late_replacement_for_next_call(
    mock_dataFB, monkeypatch
):
    listener = listeningEvent(mock_dataFB, message_queue_maxsize=1)
    clock = Mock(return_value=10.0)
    monkeypatch.setattr(_listening, "time", SimpleNamespace(monotonic=clock))
    condition = listener._receive_ready

    def delayed_wakeup(seconds):
        assert seconds == 1
        condition.release()
        try:
            listener.messageQueue.put_nowait({"body": "on time"})
            clock.return_value = 12.0
            listener._publish_body_results({"body": "late"})
        finally:
            condition.acquire()
        return True

    monkeypatch.setattr(condition, "wait", delayed_wakeup)
    assert listener.get_message_blocking(block=True, timeout=1) is None
    assert listener.get_message_blocking(block=True, timeout=0) == {"body": "late"}
    assert listener.droppedMessages == 1


@pytest.mark.asyncio
async def test_receive_timeout_does_not_consume_the_next_message(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    assert await listener.get_message(timeout=0) is None
    assert await listener.get_message(timeout=0.01) is None
    assert not listener._receivers
    body = {"body": "after timeout"}
    listener._publish_body_results(body)
    with pytest.raises(ValueError):
        await listener.get_message(timeout=-1)
    assert await listener.get_message(timeout=0) is body


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf")])
async def test_nonfinite_receive_timeout_rejects_before_wait_or_dequeue(
    mock_dataFB, timeout
):
    listener = listeningEvent(mock_dataFB)
    with pytest.raises(ValueError, match="timeout"):
        await asyncio.wait_for(listener.get_message(timeout=timeout), timeout=0.5)
    assert not listener._receivers

    body = {"body": "still available"}
    listener._publish_body_results(body)
    with pytest.raises(ValueError, match="timeout"):
        await listener.get_message(timeout=timeout)
    with pytest.raises(ValueError, match="timeout"):
        listener.get_message_blocking(block=True, timeout=timeout)
    assert listener.get_message_blocking(block=False, timeout=timeout) is body


@pytest.mark.asyncio
@pytest.mark.parametrize("on_time", [True, False])
async def test_busy_loop_uses_publish_time_for_receive_deadline(mock_dataFB, on_time):
    listener = listeningEvent(mock_dataFB)
    pending = asyncio.create_task(listener.get_message(timeout=0.03))
    await asyncio.sleep(0)
    body = {"body": "while busy"}
    if on_time:
        listener._publish_body_results(body)
    # Hold the loop deliberately until both the timer and notification are ready.
    time.sleep(0.06)
    if not on_time:
        listener._publish_body_results(body)
    if on_time:
        assert await pending is body
        assert listener.messageQueue.empty()
    else:
        assert await pending is None
        assert await listener.get_message(timeout=0) is body


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking_reader", [True, False])
async def test_late_message_cannot_use_an_earlier_messages_wakeup(
    mock_dataFB, blocking_reader
):
    listener = listeningEvent(mock_dataFB, message_queue_maxsize=1)
    pending = asyncio.create_task(listener.get_message(timeout=0.03))
    await asyncio.sleep(0)
    first = {"body": "on time"}
    listener._publish_body_results(first)
    if blocking_reader:
        assert listener.get_message_blocking() is first
    time.sleep(0.06)
    late = {"body": "late"}
    listener._publish_body_results(late)
    assert await pending is None
    assert listener.get_message_blocking() is late
    assert listener.droppedMessages == int(not blocking_reader)


@pytest.fixture
def reconnecting_listener(mock_dataFB):
    policy = ReconnectPolicy(initial_delay=0.001, max_attempts=1, jitter=0)
    listener = listeningEvent(mock_dataFB, reconnect_policy=policy)
    listener.syncToken = "offline"
    listener.lastSeqID = 42
    return listener


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rc", "reason"), [(5, "auth_required"), (1, "protocol"), (3, "retry_exhausted")]
)
async def test_terminal_exit_releases_readers_and_allows_restart(
    reconnecting_listener, monkeypatch, rc, reason
):
    listener = reconnecting_listener
    failed = Mock()
    failed.loop_forever.side_effect = lambda **kwargs: failed.on_connect(
        failed, None, {}, rc
    )
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=failed))
    reader = asyncio.create_task(listener.get_message())
    await asyncio.sleep(0)
    with pytest.raises(ConnectionFailure) as failure:
        await asyncio.wait_for(listener.connect_mqtt(), timeout=2)
    assert failure.value.reason == reason
    assert await asyncio.wait_for(reader, timeout=1) is None
    assert not listener._receivers
    assert await asyncio.wait_for(listener.get_message(), timeout=1) is None

    restarted = Mock()

    def deliver(**kwargs):
        restarted.on_connect(restarted, None, {}, 0)
        restarted.on_message(restarted, None, _mqtt_message("restarted"))
        listener.disconnect_blocking()

    restarted.loop_forever.side_effect = deliver
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=restarted))
    await asyncio.wait_for(listener.connect_mqtt(), timeout=2)
    event = await listener.get_message(timeout=0)
    assert event is not None and event["body"] == "restarted"
    assert listener.connection_state == "stopped"


@pytest.mark.asyncio
async def test_receive_survives_retry_and_disconnect_with_one_default_worker(
    reconnecting_listener, monkeypatch
):
    listener = reconnecting_listener
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    connected = asyncio.Event()
    release = threading.Event()
    offline, active = Mock(), Mock()
    offline.connect.side_effect = OSError("offline")

    def deliver_and_wait(**kwargs):
        active.on_connect(active, None, {}, 0)
        active.on_message(active, None, _mqtt_message("after reconnect"))
        loop.call_soon_threadsafe(connected.set)
        if not release.wait(5):
            raise AssertionError("MQTT stop did not release the worker")

    active.loop_forever.side_effect = deliver_and_wait
    active.disconnect.side_effect = release.set
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(side_effect=[offline, active]))
    reader = asyncio.create_task(listener.get_message())
    worker = asyncio.create_task(listener.connect_mqtt())
    try:
        await asyncio.wait_for(connected.wait(), timeout=2)
        event = await asyncio.wait_for(reader, timeout=1)
        assert event is not None and event["body"] == "after reconnect"
        assert not worker.done()

        reader = asyncio.create_task(listener.get_message())
        await asyncio.sleep(0)
        await asyncio.wait_for(listener.disconnect(), timeout=2)
        assert await asyncio.wait_for(reader, timeout=1) is None
        await asyncio.wait_for(worker, timeout=2)
        assert release.is_set() and listener.connection_state == "stopped"
    finally:
        release.set()
        reader.cancel()
        worker.cancel()
        await asyncio.gather(reader, worker, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_stopping_last_queued_start_releases_reader_without_connecting(
    reconnecting_listener, monkeypatch, cancel
):
    listener = reconnecting_listener
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    release = threading.Event()
    occupied = loop.run_in_executor(None, release.wait, 5)
    factory = Mock(side_effect=AssertionError("Disconnected before start"))
    monkeypatch.setattr(_listening.mqtt, "Client", factory)
    worker = asyncio.create_task(listener.connect_mqtt())
    reader = asyncio.create_task(listener.get_message())
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert listener._pending_starts and not reader.done()
        if cancel:
            worker.cancel()
            await asyncio.sleep(0)
        else:
            await asyncio.wait_for(listener.disconnect(), timeout=2)
        assert not occupied.done()
        if cancel:
            done, _ = await asyncio.wait({worker}, timeout=1)
            assert worker in done and worker.cancelled()
            assert not occupied.done()
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(worker, timeout=2)
        else:
            await asyncio.wait_for(worker, timeout=2)
        assert await asyncio.wait_for(reader, timeout=1) is None
        assert not listener._pending_starts and not listener._receivers
        factory.assert_not_called()
        assert listener.connection_state == "stopped"
    finally:
        release.set()
        reader.cancel()
        worker.cancel()
        await asyncio.gather(occupied, worker, reader, return_exceptions=True)


@pytest.mark.asyncio
async def test_deferred_cancellation_cannot_disconnect_a_restarted_listener(
    reconnecting_listener, monkeypatch
):
    listener = reconnecting_listener
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    cancelling = asyncio.Event()
    exited = asyncio.Event()
    resume = asyncio.Event()
    finish = _listening.finish_listener_worker

    async def delayed_cleanup(worker, stop):
        cancelling.set()
        await worker
        exited.set()
        await resume.wait()
        await finish(worker, stop)

    def client():
        mqtt = Mock()
        release = threading.Event()

        def connected(**kwargs):
            mqtt.on_connect(mqtt, None, {}, 0)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)

        mqtt.loop_forever.side_effect = connected
        mqtt.disconnect.side_effect = release.set
        return mqtt

    first, second = client(), client()
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(side_effect=[first, second]))
    monkeypatch.setattr(_listening, "finish_listener_worker", delayed_cleanup)
    original = asyncio.create_task(listener.connect_mqtt())
    tasks = [original]
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        original.cancel()
        await asyncio.wait_for(cancelling.wait(), timeout=2)
        await listener.disconnect()
        await asyncio.wait_for(exited.wait(), timeout=2)

        started.clear()
        tasks.append(asyncio.create_task(listener.connect_mqtt()))
        await asyncio.wait_for(started.wait(), timeout=2)
        reader = asyncio.create_task(listener.get_message())
        tasks.append(reader)
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(original, timeout=2)

        second.disconnect.assert_not_called()
        assert listener.connection_state == "connected"
        second.on_message(second, None, _mqtt_message("still connected"))
        event = await asyncio.wait_for(reader, timeout=1)
        assert event is not None and event["body"] == "still connected"
    finally:
        resume.set()
        await listener.disconnect()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["disconnect", "auth_required"])
async def test_overflow_does_not_publish_if_stopped_during_sequence_request(
    mock_dataFB, monkeypatch, stop
):
    listener = listeningEvent(mock_dataFB)
    listener.syncToken = "stale"
    listener.lastSeqID = 12
    client = Mock()
    listener.mqtt = client
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def refresh(request, **kwargs):
        assert request.method == "POST"
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        threads = {"sync_sequence_id": "42", "nodes": []}
        data = {"viewer": {"message_threads": threads}}
        return httpx.Response(200, request=request, json={"o0": {"data": data}})

    post = Mock(side_effect=refresh)
    monkeypatch.setattr(httpx.Client, "send", post)
    message = SimpleNamespace(payload=b'{"errorCode":100}')
    task = asyncio.create_task(
        asyncio.to_thread(listener._on_message, client, None, message)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        if stop == "disconnect":
            await listener.disconnect()
        else:
            listener._on_connect(client, None, {}, 5)
        release.set()
        await asyncio.wait_for(task, timeout=2)
        post.assert_called_once()
        assert listener.lastSeqID == 42
        client.disconnect.assert_called_once_with()
        client.publish.assert_not_called()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("expired_token", [False, True])
async def test_mqtt_overflow_blocks_account_only_for_terminal_auth(
    monkeypatch, expired_token
):
    paths = []
    batch = "/api/graphqlbatch/"

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/":
            token = "fresh" if batch in paths else "initial"
            return httpx.Response(
                200,
                text=(
                    f'DTSGInitialData",[],{{"token":"{token}"}} jazoest=22421"'
                    ' sessionId":"fixture" "actorID":"101" client_revision":123456,'
                ),
            )
        if request.url.path == batch:
            if paths.count(batch) == 1:
                if expired_token:
                    return httpx.Response(
                        403, json={"error": {"code": "FB_DTSG_EXPIRED"}}
                    )
                return httpx.Response(403)
            threads = {"sync_sequence_id": "42", "nodes": []}
            data = {"viewer": {"message_threads": threads}}
            return httpx.Response(200, json={"o0": {"data": data}})
        assert request.url.path == "/messaging/send/"
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid"}]}}
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    async with AccountTransport(http2=False):
        session = await dataGetHome("c_user=101; xs=fixture;")
        listener = listeningEvent(session)
        listener.syncToken = "stale"
        listener.lastSeqID = 12
        client = Mock()
        msg = SimpleNamespace(payload=b'{"errorCode":"ERROR_QUEUE_OVERFLOW"}')
        await asyncio.to_thread(listener._on_message, client, None, msg)
        if expired_token:
            assert listener._fatal_reason is None
            assert listener.lastSeqID == 42
            assert session["fb_dtsg"] == "fresh"
            client.publish.assert_called_once()
            assert (await SendAPI().send(session, "test", 900))["success"] == 1
            assert paths == ["/", batch, "/", batch, "/messaging/send/"]
        else:
            assert listener._fatal_reason == "auth_required"
            client.publish.assert_not_called()
            with pytest.raises(TransportError) as failure:
                await SendAPI().send(session, "test", 900)
            assert failure.value.reason == "auth_required"
            assert paths == ["/", batch]
