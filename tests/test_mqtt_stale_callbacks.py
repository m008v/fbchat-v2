"""Callback của client MQTT đã bị thay thế không được sửa phiên hiện tại."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from _messaging import _listening
from _messaging._reconnect import ReconnectPolicy


@pytest.mark.parametrize("phase", ["between_clients", "after_reconnect"])
@pytest.mark.parametrize("callback", ["message", "connect", "disconnect"])
def test_retired_client_cannot_change_state_or_resume_data(
    mock_dataFB, monkeypatch, phase, callback
):
    listener = _listening.listeningEvent(
        mock_dataFB,
        reconnect_policy=ReconnectPolicy(initial_delay=0.001, jitter=0, max_attempts=1),
    )
    listener.syncToken = "current"
    listener.lastSeqID = 42
    retired, current = Mock(), Mock()
    retired.loop_forever.side_effect = lambda **kw: retired.on_connect(
        retired, None, {}, 0
    )
    observed = []

    def late_callback():
        before = listener.connection_status
        if callback == "message":
            payload = {
                "syncToken": "obsolete",
                "firstDeltaSeqId": 99,
                "deltas": [
                    {
                        "body": "late",
                        "messageMetadata": {"threadKey": {"threadFbId": "7"}},
                    }
                ],
            }
            msg = SimpleNamespace(payload=json.dumps(payload).encode())
            retired.on_message(retired, None, msg)
        elif callback == "connect":
            retired.on_connect(retired, None, {}, 5)
        else:
            retired.on_disconnect(retired, None, 1)
        observed.append((before, listener.connection_status))

    def clients():
        yield retired
        if phase == "between_clients":
            late_callback()
        yield current

    def on_reconnect(**kwargs):
        current.on_connect(current, None, {}, 0)
        if phase == "after_reconnect":
            late_callback()
        listener.disconnect_blocking()

    current.loop_forever.side_effect = on_reconnect
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(side_effect=clients()))
    listener.connect_mqtt_blocking()

    ((before, after),) = observed
    assert before == after
    assert listener.get_message_blocking() is None
    assert (listener.syncToken, listener.lastSeqID) == ("current", 42)
    current.publish.assert_called_once()
    topic, data = current.publish.call_args.args
    assert topic == "/messenger_sync_get_diffs"
    resume = json.loads(data)
    assert (resume["sync_token"], resume["last_seq_id"]) == ("current", 42)


def test_late_connack_after_cleanup_does_not_disconnect_again(mock_dataFB, monkeypatch):
    listener = _listening.listeningEvent(
        mock_dataFB, reconnect_policy=ReconnectPolicy(max_attempts=0)
    )
    client = Mock()
    client.loop_forever.side_effect = lambda **kw: listener.disconnect_blocking()
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=client))
    listener.connect_mqtt_blocking()

    client.disconnect.reset_mock()
    client.on_connect(client, None, {}, 0)
    client.disconnect.assert_not_called()


def test_disconnect_while_decoding_overflow_preserves_resume_data(mock_dataFB):
    listener = _listening.listeningEvent(mock_dataFB)
    listener.syncToken = "current"
    listener.lastSeqID = 42
    client = Mock()
    listener.mqtt = client

    def stop_before_decode(encoding):
        listener.disconnect_blocking()
        return '{"errorCode":100,"lastIssuedSeqId":99}'

    payload = Mock()
    payload.decode.side_effect = stop_before_decode
    listener._on_message(client, None, SimpleNamespace(payload=payload))
    assert listener.connection_state == "stopped"
    assert (listener.syncToken, listener.lastSeqID) == ("current", 42)
    assert listener.retry_count == 0
    client.publish.assert_not_called()


def test_disconnect_during_delta_parsing_discards_in_flight_message(
    mock_dataFB, monkeypatch
):
    listener = _listening.listeningEvent(
        mock_dataFB, reconnect_policy=ReconnectPolicy(max_attempts=0)
    )
    listener.syncToken = "current"
    listener.lastSeqID = 42
    before = listener.bodyResults.copy()
    payload = {
        "syncToken": "obsolete",
        "firstDeltaSeqId": 99,
        "deltas": [
            {
                "body": "late",
                "messageMetadata": {
                    "messageId": "mid-late",
                    "threadKey": {"threadFbId": "7"},
                },
            }
        ],
    }
    message = SimpleNamespace(payload=json.dumps(payload).encode())
    client = Mock()
    parsing, resume, finished = Event(), Event(), Event()
    parse = listener._body_from_delta

    def pause_in_parser(delta):
        parsing.set()
        assert resume.wait(5)
        return parse(delta)

    def receive(**kwargs):
        client.on_connect(client, None, {}, 0)
        client.on_message(client, None, message)
        finished.set()

    client.loop_forever.side_effect = receive
    monkeypatch.setattr(_listening.mqtt, "Client", Mock(return_value=client))
    monkeypatch.setattr(listener, "_body_from_delta", pause_in_parser)
    with ThreadPoolExecutor(max_workers=1) as executor:
        worker = executor.submit(listener.connect_mqtt_blocking)
        try:
            assert parsing.wait(5)
            listener.disconnect_blocking()
        finally:
            resume.set()
        worker.result(timeout=5)

    assert finished.is_set()
    assert listener.connection_state == "stopped"
    assert listener.get_message_blocking() is None
    assert listener.bodyResults == before
    assert not listener._recent_messages
    assert (listener.syncToken, listener.lastSeqID) == ("current", 42)
