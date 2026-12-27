"""Exercise real Paho clients and callback signatures without opening a socket."""

from __future__ import annotations

from unittest.mock import Mock

import paho.mqtt.client as mqtt
import pytest

from _messaging import _editMessage
from _messaging._listening import listeningEvent


def _connack(client: mqtt.Client, rc: int) -> None:
    if hasattr(mqtt, "CallbackAPIVersion"):
        assert client.callback_api_version is mqtt.CallbackAPIVersion.VERSION2
        reason = mqtt.convert_connack_rc_to_reason_code(rc)
        client.on_connect(client, None, mqtt.ConnectFlags(False), reason, None)
    else:
        client.on_connect(client, None, {}, rc)


def _connection_lost(client: mqtt.Client) -> None:
    if hasattr(mqtt, "CallbackAPIVersion"):
        reason = mqtt.convert_disconnect_error_code_to_reason_code(
            mqtt.MQTT_ERR_CONN_LOST
        )
        client.on_disconnect(client, None, mqtt.DisconnectFlags(False), reason, None)
    else:
        client.on_disconnect(client, None, mqtt.MQTT_ERR_CONN_LOST)


@pytest.mark.parametrize(
    ("rc", "state", "reason"),
    [
        (0, "connected", ""),
        (1, "fatal", "protocol"),
        (2, "fatal", "protocol"),
        (3, "reconnecting", "network"),
        (4, "auth_required", "auth_required"),
        (5, "auth_required", "auth_required"),
    ],
)
def test_listener_paho_callbacks_keep_mqtt3_retry_policy(
    mock_dataFB, rc, state, reason
):
    listener = listeningEvent(mock_dataFB)
    listener._connection_tracker.update("starting")
    listener.syncToken = "offline-token"
    listener.lastSeqID = 42
    client = listener._build_client()
    client.publish = Mock()
    client.disconnect = Mock()

    _connack(client, rc)

    assert listener.connection_state == state
    assert listener.connection_status["reason"] == reason
    if rc:
        client.disconnect.assert_called_once()
        client.publish.assert_not_called()
    else:
        client.publish.assert_called_once()
        _connection_lost(client)
        assert listener.connection_state == "reconnecting"


@pytest.mark.parametrize(
    ("rc", "interrupted"), [(0, False), (0, True), (3, False), (4, False), (5, False)]
)
def test_ls_paho_callbacks_preserve_publish_and_auth_errors(
    monkeypatch, mock_dataFB, rc, interrupted
):
    transport = Mock()
    transport._resolve_proxy.return_value = None
    monkeypatch.setattr(_editMessage, "current_account_transport", lambda: transport)
    client = _editMessage._make_mqtt_client(mock_dataFB)
    monkeypatch.setattr(_editMessage, "_make_mqtt_client", Mock(return_value=client))
    client.connect = Mock()
    client.publish = Mock(return_value=Mock(rc=mqtt.MQTT_ERR_SUCCESS))
    client.loop_stop = Mock()
    client.disconnect = Mock()

    def callbacks():
        _connack(client, rc)
        if rc:
            return
        if interrupted:
            _connection_lost(client)
        elif hasattr(mqtt, "CallbackAPIVersion"):
            reason = mqtt.ReasonCode(mqtt.PacketTypes.PUBACK)
            client.on_publish(client, None, 1, reason, None)
        else:
            client.on_publish(client, None, 1)

    client.loop_start = callbacks
    result = _editMessage._publish_ls_requests(
        mock_dataFB, {"request_id": 1}, timeout=0
    )

    assert transport._require_auth.call_count == (1 if rc in (4, 5) else 0)
    if rc:
        client.publish.assert_not_called()
        assert result["payload"]["errors"] == [f"MQTT connect failed: {rc}"]
    elif interrupted:
        assert result["payload"]["errors"][0].startswith(
            "MQTT disconnected before publish:"
        )
    else:
        assert result["success"] == 1
        assert result["payload"] == {"published": 1, "expected": 1}
