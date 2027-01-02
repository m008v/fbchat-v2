"""Shared MQTT 3.1 WebSocket options and Paho callback compatibility."""

from __future__ import annotations

from typing import Any

import paho.mqtt.client as mqtt

# Paho 2 translates MQTT 3 CONNACK return codes into MQTT 5 ReasonCode values.
# Use Paho's own translation to retain the MQTT 3 codes in our API and retry policy.
_CONNACK_CODES = {
    mqtt.convert_connack_rc_to_reason_code(code).value: code.value
    for code in getattr(mqtt, "ConnackCode", ())
}


def connack_rc(reason_code: object) -> object:  # Quy đổi mã CONNACK về chuẩn MQTT 3.
    value = getattr(reason_code, "value", reason_code)
    return _CONNACK_CODES.get(value, value) if isinstance(value, int) else reason_code


def mqtt_client_options() -> dict[str, Any]:  # Chọn cấu hình theo phiên bản Paho.
    options: dict[str, Any] = {
        "client_id": "mqttwsclient",
        "clean_session": True,
        "protocol": mqtt.MQTTv31,
        "transport": "websockets",
    }
    if hasattr(mqtt, "CallbackAPIVersion"):
        options["callback_api_version"] = mqtt.CallbackAPIVersion.VERSION2
    return options
