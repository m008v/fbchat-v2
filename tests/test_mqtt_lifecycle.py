"""Kiểm tra nhận tin qua nhiều lần nối lại và khi hủy listener MQTT."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from _messaging import _listening
from _messaging._reconnect import ReconnectPolicy


def _batch(token, seq, *ids):
    payload = {
        "syncToken": token,
        "firstDeltaSeqId": seq,
        "deltas": [
            {
                "body": mid,
                "messageMetadata": {
                    "messageId": mid,
                    "threadKey": {"threadFbId": "7"},
                },
            }
            for mid in ids
        ],
    }
    return SimpleNamespace(payload=json.dumps(payload).encode())


def test_resume_publish_failure_preserves_cursor_and_filters_replayed_batch(
    mock_dataFB, monkeypatch
):
    listener = _listening.listeningEvent(
        mock_dataFB,
        message_queue_maxsize=2,
        reconnect_policy=ReconnectPolicy(initial_delay=0.001, jitter=0, max_attempts=2),
    )
    listener.syncToken = "initial"
    listener.lastSeqID = 42
    first, failed, active = Mock(), Mock(), Mock()
    failed.publish.return_value.rc = _listening.mqtt.MQTT_ERR_NO_CONN
    states = []

    def receive(client, batch=None):
        client.on_connect(client, None, {}, 0)
        states.append(listener.connection_state)
        if batch is not None:
            client.on_message(client, None, batch)
        if client is active:
            listener.disconnect_blocking()

    first.loop_forever.side_effect = lambda **kw: receive(
        first, _batch("valid", 45, "a", "b")
    )
    failed.loop_forever.side_effect = lambda **kw: receive(failed)
    active.loop_forever.side_effect = lambda **kw: receive(
        active, _batch("outdated", 43, "b", "c")
    )
    monkeypatch.setattr(
        _listening.mqtt, "Client", Mock(side_effect=[first, failed, active])
    )
    listener.connect_mqtt_blocking()

    assert states == ["connected", "reconnecting", "connected"]
    for client in (failed, active):
        client.publish.assert_called_once()
        topic, data = client.publish.call_args.args
        assert topic == "/messenger_sync_get_diffs"
        resume = json.loads(data)
        assert (resume["sync_token"], resume["last_seq_id"]) == ("valid", 45)
    assert (listener.syncToken, listener.lastSeqID) == ("valid", 45)
    assert listener.droppedMessages == 1
    assert [listener.get_message_blocking()["body"] for _ in range(2)] == ["b", "c"]
    assert listener.bodyResults["body"] == "c"


@pytest.mark.asyncio
async def test_cancel_owner_releases_both_reader_types_and_rejects_late_delivery(
    mock_dataFB, monkeypatch
):
    listener = _listening.listeningEvent(
        mock_dataFB, reconnect_policy=ReconnectPolicy(max_attempts=0)
    )
    listener.syncToken = "original"
    listener.lastSeqID = 42
    client = Mock()
    loop = asyncio.get_running_loop()
    connected = asyncio.Event()
    reading = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    wait = listener._receive_ready.wait

    def signal_reader(timeout=None):
        loop.call_soon_threadsafe(reading.set)
        return wait(timeout)

    def deliver_during_shutdown(**kwargs):
        client.on_connect(client, None, {}, 0)
        loop.call_soon_threadsafe(connected.set)
        if release.wait(5):
            client.on_message(client, None, _batch("late", 43, "late"))
            finished.set()

    monkeypatch.setattr(listener._receive_ready, "wait", signal_reader)
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=client))
    client.loop_forever.side_effect = deliver_during_shutdown
    client.disconnect.side_effect = release.set
    owner = asyncio.create_task(listener.connect_mqtt())
    pending = []
    try:
        await asyncio.wait_for(connected.wait(), timeout=2)
        pending.append(asyncio.create_task(listener.get_message(timeout=5)))
        pending.append(
            asyncio.create_task(
                asyncio.to_thread(listener.get_message_blocking, True, 5)
            )
        )
        await asyncio.wait_for(reading.wait(), timeout=2)
        assert all(not reader.done() for reader in pending)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(owner, timeout=2)
        assert finished.is_set()
        assert await asyncio.wait_for(asyncio.gather(*pending), timeout=2) == [
            None,
            None,
        ]
        assert listener.connection_state == "stopped"
        assert listener.get_message_blocking() is None
        assert (listener.syncToken, listener.lastSeqID) == ("original", 42)
    finally:
        release.set()
        for task in (owner, *pending):
            task.cancel()
        await asyncio.gather(owner, *pending, return_exceptions=True)
