"""Kiểm tra trạng thái ứng dụng nhìn thấy khi listener đọc sự kiện từ bridge."""

from unittest.mock import Mock

import pytest

from _messaging import _listening_e2ee as e2ee


@pytest.fixture
def bridge(monkeypatch):
    process = Mock(spec=e2ee._BridgeProcess)
    process.events = Mock()
    monkeypatch.setattr(e2ee, "_BridgeProcess", Mock(return_value=process))
    return process


@pytest.fixture
def listener(mock_dataFB):
    return e2ee.listeningE2EEEvent(mock_dataFB, binary_path="offline-bridge")


def test_restart_requires_new_handshake_before_native_events_restore_readiness(
    bridge, listener
):
    bridge.events.get.side_effect = [
        {"type": "closed"},
        {"type": "ready"},
        {
            "type": e2ee._BRIDGE_STATE_EVENT,
            "data": {"connected": True, "e2eeConnected": True},
        },
        {"type": "reconnected"},
        {"type": "e2eeConnected"},
        {
            "type": e2ee._BRIDGE_STATE_EVENT,
            "data": {
                "generationRecovering": False,
                "connected": True,
                "e2eeConnected": False,
            },
        },
        {"type": "potential_message_gap"},
        {"type": "e2eeConnected"},
    ]
    observed = []

    @listener.on_message
    def receive(event):
        regular = listener.wait_until_connected(0)
        encrypted = listener.wait_until_connected(0, require_e2ee=True)
        status = listener.connection_status
        observed.append(
            (event["type"], status["state"], status["reason"], regular, encrypted)
        )
        if encrypted:
            listener.stop()

    listener.connect_mqtt_blocking()
    assert observed == [
        ("closed", "reconnecting", "network", False, False),
        ("ready", "reconnecting", "network", False, False),
        ("reconnected", "reconnecting", "network", False, False),
        ("e2eeConnected", "reconnecting", "network", False, False),
        ("potential_message_gap", "reconnecting", "message_gap_possible", True, False),
        ("e2eeConnected", "connected", "", True, True),
    ]


def test_terminal_disconnect_is_delivered_after_state_change_before_error(
    bridge, listener
):
    event = {"type": "disconnected", "data": {"failureCode": "auth_failed"}}
    bridge.events.get.side_effect = [event, {"type": "ready"}]
    observed = []
    listener.on_message(lambda evt: observed.append((evt, listener.connection_state)))

    with pytest.raises(e2ee.BridgeError, match="authentication"):
        listener.connect_mqtt_blocking()
    assert observed == [(event, "auth_required")]
    assert listener.connection_state == "auth_required"


def test_stop_from_fatal_callback_ends_poll_without_raising(bridge, listener):
    bridge.events.get.side_effect = [{"type": "bridge_fatal", "reason": "protocol"}]
    failures = []
    delivered = []
    listener.on_message(delivered.append)

    def stop_on_fatal(status):
        if status["state"] == "fatal":
            failures.append((status["reason"], listener.wait_until_connected(0)))
            listener.stop()

    listener.set_connection_state_callback(stop_on_fatal)
    listener.connect_mqtt_blocking()
    assert failures == [("protocol", False)]
    assert delivered == []
    assert listener.connection_state == "stopped"
    assert not listener.wait_until_connected(0)
    bridge.close.assert_called_once()


def test_stop_while_reading_discards_in_flight_event(bridge, listener):
    def read_event(*, timeout):
        listener.stop()
        return {"type": "ready"}

    bridge.events.get.side_effect = read_event
    delivered = []
    listener.on_message(delivered.append)
    listener.connect_mqtt_blocking()
    assert delivered == []
    assert listener.connection_state == "stopped"
    assert not listener.wait_until_connected(0)
