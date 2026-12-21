"""Exercise the same structured failures at startup, replay and native recovery."""

from __future__ import annotations

from pathlib import Path
from queue import Queue
from typing import Any
from unittest.mock import Mock

import pytest

from _messaging import _bridge_process
from _messaging import _listening_e2ee as e2ee
from _messaging._bridge_errors import _decode_bridge_response
from _messaging._reconnect import ReconnectPolicy

Failure = tuple[dict[str, Any], str]


@pytest.fixture(
    params=[
        ({"failureCode": "connection_failed", "permanent": True}, "unknown"),
        ({"failureCode": "connection_failed", "retryable": False}, "unknown"),
        (
            {
                "failureCode": "network_disconnected",
                "permanent": True,
                "retryable": True,
            },
            "unknown",
        ),
        ({"failureCode": "unknown", "retryable": True}, "unknown"),
        ({"failureCode": "future_network_error"}, "unknown"),
        ({"retryable": False}, "unknown"),
        ({"failureCode": "auth_failed", "retryable": False}, "auth_required"),
        ({"failureCode": "network_disconnected", "retryable": True}, "network"),
        ({"failureCode": "connection_failed", "retryable": True}, "network"),
    ],
    ids=[
        "permanent",
        "no-retry",
        "conflict",
        "unknown",
        "future",
        "no-code",
        "auth",
        "network",
        "connection-failed",
    ],
)
def failure(request: pytest.FixtureRequest) -> Failure:
    return request.param


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch) -> e2ee._BridgeProcess:
    def spawn(process: e2ee._BridgeProcess) -> int:
        def terminate() -> None:
            assert process._recovery_owner is not None
            proc.poll.return_value = -1

        process._generation += 1
        process._timed_out_generation = None
        process._writer_queue = Queue()
        proc = Mock()
        proc.poll.return_value = None
        proc.terminate.side_effect = terminate
        process._proc = proc
        return process._generation

    monkeypatch.setattr(e2ee._BridgeProcess, "_spawn", spawn)
    process = e2ee._BridgeProcess(Path("offline-bridge"))
    process._connect_cfg = {"cookies": {}}
    process._enable_e2ee = False
    monkeypatch.setattr(process, "_validate_contract", Mock(return_value={}))
    return process


@pytest.mark.parametrize("max_attempts", [3, None])
@pytest.mark.parametrize("stage", ["startup", "replacement", "recovery"])
def test_retry_only_classified_network_failures(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    failure: Failure,
    max_attempts: int | None,
    stage: str,
) -> None:
    status, reason = failure
    response = {"error": "network unavailable", **status}
    if "failureCode" in response:
        response["errorCode"] = response.pop("failureCode")
    bridge._reconnect_policy = ReconnectPolicy(max_attempts=max_attempts)
    # A second call succeeds even for a forbidden retry, so an unlimited
    # policy cannot hang the suite if the guard regresses.
    attempts = 0

    def rpc(method: str, params: object, timeout: float) -> dict[str, Any]:
        nonlocal attempts
        if method == "connect":
            attempts += 1
            if attempts == 1:
                if stage == "replacement":
                    bridge._proc.poll.return_value = 1
                return _decode_bridge_response(method, {"ok": False, **response})
        return {"connected": True}

    monkeypatch.setattr(bridge, "_call_blocking_impl", rpc)
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))
    if stage == "recovery":
        recovered, count = bridge._recover_process(0)
        assert recovered is (reason == "network")
        assert count == 1
        events = list(bridge.events.queue)
        if not recovered:
            assert events[-1]["type"] == "bridge_fatal"
            assert events[-1]["reason"] == reason
            assert events[-1]["retries"] == 1
    elif reason == "network":
        bridge.connect_client(bridge._connect_cfg, enable_e2ee=False)
    else:
        with pytest.raises(e2ee.BridgeStartupError) as raised:
            bridge.connect_client(bridge._connect_cfg, enable_e2ee=False)
        assert e2ee._classify_bridge_connection_error(raised.value) == reason
    assert attempts == (2 if reason == "network" else 1)
    assert bridge._recovery_owner is None


@pytest.mark.parametrize(
    ("error_type", "reason"),
    [
        (FileNotFoundError, "configuration"),
        (PermissionError, "configuration"),
        (RuntimeError, "unknown"),
    ],
)
def test_replacement_spawn_error_does_not_inherit_network_retry(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    error_type: type[Exception],
    reason: str,
) -> None:
    bridge._reconnect_policy = ReconnectPolicy(max_attempts=2)
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))
    spawn = bridge._spawn
    launches = 0

    def spawn_with_failed_replacement() -> int:
        nonlocal launches
        launches += 1
        if launches == 2:
            raise error_type("cannot start replacement")
        return spawn()

    def rpc(method: str, params: object, timeout: float) -> dict[str, Any]:
        if method == "connect" and launches == 1:
            bridge._proc.poll.return_value = 1
            raise e2ee._BridgeConnectionError("network_disconnected", retryable=True)
        return {"connected": True}

    monkeypatch.setattr(bridge, "_spawn", spawn_with_failed_replacement)
    monkeypatch.setattr(bridge, "_call_blocking_impl", rpc)
    assert bridge._recover_process(0) == (False, 1)
    assert launches == 2
    assert bridge._recovery_owner is None
    fatal = list(bridge.events.queue)[-1]
    assert fatal["type"] == "bridge_fatal"
    assert fatal["reason"] == reason
    assert fatal["retries"] == 1


@pytest.mark.parametrize("outcome", ["ready", "terminal", "termination-failed"])
def test_recovery_uses_generation_replaced_during_startup(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    outcome: str,
) -> None:
    bridge._reconnect_policy = ReconnectPolicy(max_attempts=2)
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))

    def rpc(method: str, params: object, timeout: float) -> dict[str, Any]:
        if bridge._generation == 2 and method == "connect":
            bridge._taint_generation(bridge._proc, 2)
            raise e2ee.BridgeError("connect RPC timed out")
        if method == "isConnected" and outcome != "ready":
            if outcome == "termination-failed":
                bridge._proc.terminate.side_effect = OSError("terminate failed")
                bridge._proc.kill.side_effect = OSError("kill failed")
            return {"failureCode": "connection_failed", "permanent": True}
        return {"connected": True}

    monkeypatch.setattr(bridge, "_call_blocking_impl", rpc)
    assert bridge._recover_process(0) == (outcome == "ready", 1)
    assert bridge._recovery_owner is None
    assert bridge._generation == 3
    events = list(bridge.events.queue)
    if outcome == "ready":
        assert events[-2]["data"]["generationRecovering"] is False
        assert events[-2]["data"]["generation"] == 3
        assert events[-1]["type"] == "potential_message_gap"
        assert events[-1]["data"]["generation"] == 3
        assert bridge._proc.poll() is None
    else:
        assert events[-1]["type"] == "bridge_fatal"
        assert events[-1]["reason"] == "unknown"
        assert (bridge._proc.poll() is None) is (outcome == "termination-failed")
        with pytest.raises(e2ee.BridgeError, match="recovering"):
            bridge.call_blocking("markRead")


@pytest.mark.parametrize(
    ("error", "retry"),
    [
        (e2ee.BridgeError("health response rejected"), False),
        (e2ee._BridgeConnectionError("connection_failed", permanent=True), False),
        (e2ee._BridgeConnectionError("connection_failed", retryable=False), False),
        (e2ee.BridgeError("health RPC timed out"), True),
    ],
)
def test_probe_rpc_errors_gate_recovery(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    error: e2ee.BridgeError,
    retry: bool,
) -> None:
    bridge._reconnect_policy = ReconnectPolicy(max_attempts=None)
    recover = Mock(return_value=(False, 0))
    monkeypatch.setattr(bridge, "_recover_process", recover)
    monkeypatch.setattr(bridge, "_probe_health", Mock(side_effect=error))
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))
    bridge._watchdog_loop()
    if retry:
        recover.assert_called_once_with(0)
        assert bridge.events.empty()
    else:
        recover.assert_not_called()
        fatal = bridge.events.get_nowait()
        assert fatal["type"] == "bridge_fatal"
        assert fatal["reason"] == "unknown"
        assert fatal["retries"] == 0


@pytest.mark.parametrize("require_e2ee", [False, True])
@pytest.mark.parametrize("ready_at", [0.29, 0.30, 0.33])
def test_readiness_respects_remaining_deadline(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    require_e2ee: bool,
    ready_at: float,
) -> None:
    clock = Mock()
    clock.monotonic.return_value = 0.0
    monkeypatch.setattr(_bridge_process, "time", clock)
    budgets = []

    def probe(method, *, timeout):
        assert method == "isConnected"
        budgets.append(timeout)
        ready = len(budgets) == 2
        clock.monotonic.return_value = ready_at if ready else 0.02
        return {"connected": ready, "e2eeConnected": ready}

    def poll(delay):
        clock.monotonic.return_value += delay

    monkeypatch.setattr(bridge, "call_blocking", probe)
    monkeypatch.setattr(bridge._stop_event, "wait", poll)
    if ready_at < 0.30:
        bridge._wait_for_connection(require_e2ee=require_e2ee, timeout=0.30)
    else:
        with pytest.raises(e2ee.BridgeError, match="did not become ready"):
            bridge._wait_for_connection(require_e2ee=require_e2ee, timeout=0.30)
    assert budgets == pytest.approx([0.30, 0.03])


def test_readiness_wait_deducts_probe_duration(monkeypatch, bridge):
    clock = Mock()
    clock.monotonic.side_effect = [0.0, 0.0, 0.12, 0.20]
    monkeypatch.setattr(_bridge_process, "time", clock)
    monkeypatch.setattr(
        bridge, "call_blocking", Mock(return_value={"connected": False})
    )
    wait = Mock()
    monkeypatch.setattr(bridge._stop_event, "wait", wait)
    with pytest.raises(e2ee.BridgeError, match="did not become ready"):
        bridge._wait_for_connection(require_e2ee=False, timeout=0.20)
    wait.assert_called_once_with(pytest.approx(0.08))


def test_readiness_and_watchdog_honor_structured_status(
    monkeypatch: pytest.MonkeyPatch,
    bridge: e2ee._BridgeProcess,
    failure: Failure,
) -> None:
    status, reason = failure
    bridge._reconnect_policy = ReconnectPolicy(max_attempts=None)
    pending = {"connected": False, "nativeReconnecting": True, **status}
    rpc = Mock(side_effect=[pending, {"connected": True}])
    monkeypatch.setattr(bridge, "_call_blocking_impl", rpc)
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))
    if reason == "network":
        bridge._wait_for_connection(require_e2ee=False, timeout=1)
        assert rpc.call_count == 2
    else:
        with pytest.raises(e2ee._BridgeConnectionError) as raised:
            bridge._wait_for_connection(require_e2ee=False, timeout=1)
        assert e2ee._classify_bridge_connection_error(raised.value) == reason
        assert rpc.call_count == 1

    monkeypatch.setattr(bridge, "_call_blocking_impl", Mock(return_value=pending))
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(side_effect=[False, True]))
    bridge._watchdog_loop()
    state = bridge.events.get_nowait()
    assert state["data"]["reason"] == reason
    if reason != "network":
        fatal = bridge.events.get_nowait()
        assert fatal["type"] == "bridge_fatal"
        assert fatal["reason"] == reason
        assert fatal["retries"] == 0
    assert bridge.events.empty()


def test_disconnect_event_respects_retry_veto(
    mock_dataFB: dict[str, Any], failure: Failure
) -> None:
    status, reason = failure
    listener = e2ee.listeningE2EEEvent(mock_dataFB)
    bridge = Mock(spec=e2ee._BridgeProcess)
    bridge.events = Queue()
    listener._bridge = bridge
    listener._update_connection_state("starting")
    listener._update_connection_state("connected")
    bridge.events.put({"type": "disconnected", "data": status})
    bridge.events.put({"type": "bridge_fatal", "reason": "retry_exhausted"})
    with pytest.raises(e2ee.BridgeError) as raised:
        listener._poll_loop(bridge)
    if reason == "network":
        assert "exhausted its retry budget" in str(raised.value)
    expected = "retry_exhausted" if reason == "network" else reason
    assert listener.connection_status["reason"] == expected
    assert bridge.events.empty() is (reason == "network")
