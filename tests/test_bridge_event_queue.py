"""Kiểm tra hàng đợi bridge khi reader và listener chạy lệch nhịp."""

from __future__ import annotations

import json
import queue
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from _core._metrics import BotMetrics
from _messaging import _listening_e2ee as e2ee


@pytest.fixture
def bridge(monkeypatch):
    def spawn(process):
        process._generation = 1
        process._proc = Mock()
        process._proc.poll.return_value = 0
        process._writer_queue = queue.Queue()
        return 1

    monkeypatch.setattr(e2ee._BridgeProcess, "_spawn", spawn)
    monkeypatch.setattr(e2ee._BridgeProcess, "MAX_EVENT_QUEUE_SIZE", 2)
    process = e2ee._BridgeProcess(Path("offline-bridge"))
    try:
        yield process
    finally:
        process.close()


def _message(number: int) -> dict[str, Any]:
    return {"type": "message", "data": {"id": str(number)}}


def _recovered(generation: int, *, encrypted: bool = True) -> dict[str, Any]:
    return {
        "type": e2ee._BRIDGE_STATE_EVENT,
        "data": {
            "generation": generation,
            "generationRecovering": False,
            "connected": True,
            "e2eeConnected": encrypted,
        },
    }


@pytest.fixture
def listener(bridge):
    listener = e2ee.listeningE2EEEvent({})
    listener._bridge = bridge
    listener._update_connection_state("starting")
    listener._update_connection_state("connected")
    listener._set_ready_flags(regular=True, e2ee=True)
    bridge._on_terminal = listener._latch_terminal
    return listener


def _run_listener(listener):
    with ThreadPoolExecutor(max_workers=1) as pool:
        poll = pool.submit(listener._poll_loop)
        try:
            poll.result(timeout=3)
        finally:
            listener.stop()


def test_consumer_makes_room_between_full_and_replacement(bridge, monkeypatch, capsys):
    bridge._metrics = BotMetrics()
    bridge._enqueue_event(_message(1))
    bridge._enqueue_event(_message(2))
    put = bridge.events.put_nowait
    consumed = []

    def interleave(item):
        try:
            put(item)
        except queue.Full:
            consumed.append(bridge.events.get_nowait())
            bridge.events.task_done()
            raise

    monkeypatch.setattr(bridge.events, "put_nowait", interleave)
    bridge._enqueue_event(_message(3))
    assert consumed == [_message(1)]
    assert bridge.dropped_event_count == bridge._metrics.snapshot().dropped_events == 0
    assert not capsys.readouterr().err
    assert bridge.events.qsize() == 2
    for i in (2, 3):
        assert bridge.events.get_nowait() == _message(i)
        bridge.events.task_done()
    assert bridge.events.unfinished_tasks == 0


def test_real_overflow_counts_only_displaced_events(bridge):
    bridge._metrics = BotMetrics()
    for index in range(16):
        bridge._enqueue_event(_message(index))
    assert bridge.dropped_event_count == bridge._metrics.snapshot().dropped_events == 14
    for i in (14, 15):
        assert bridge.events.get_nowait() == _message(i)
        bridge.events.task_done()
    assert bridge.events.unfinished_tasks == 0


@pytest.mark.parametrize(
    ("transitions", "expected"),
    [
        ([_recovered(2)], (True, True)),
        ([_recovered(2, encrypted=False)], (True, False)),
        (
            [_recovered(2), {"type": "closed", "data": {"generation": 2}}],
            (False, False),
        ),
        (
            [
                _recovered(2),
                {"type": "closed", "data": {"generation": 2}},
                _recovered(3, encrypted=False),
            ],
            (True, False),
        ),
        (
            [
                _recovered(2),
                {"type": "disconnected", "data": {"isE2EE": True}},
            ],
            (True, False),
        ),
        (
            [
                _recovered(2),
                {
                    "type": e2ee._BRIDGE_STATE_EVENT,
                    "data": {"connected": False, "e2eeConnected": True},
                },
            ],
            (False, True),
        ),
    ],
)
def test_overflow_preserves_generation_before_remaining_messages(
    bridge, listener, transitions, expected
):
    observed = []

    @listener.on_message
    def receive(event):
        if event["type"] == "closed":
            # Mô phỏng reader ghi thêm trong khi callback giữ poll loop.
            for transition in transitions:
                bridge._enqueue_event(transition)
            bridge._enqueue_event(_message(1))
            bridge._enqueue_event(_message(2))
            return
        observed.append(
            (
                event,
                (listener._connected.is_set(), listener._e2ee_connected.is_set()),
            )
        )
        if event == _message(2):
            listener.stop()

    bridge._enqueue_event({"type": "closed", "data": {"generation": 1}})
    _run_listener(listener)
    assert observed == [(_message(1), expected), (_message(2), expected)]
    assert bridge.dropped_event_count == len(transitions)


@pytest.mark.parametrize(
    ("encrypted", "next_event", "expected"),
    [
        (True, {"type": "disconnected", "data": {"isE2EE": False}}, (False, True)),
        (True, {"type": "disconnected", "data": {"isE2EE": True}}, (True, False)),
        (False, {"type": "e2eeConnected"}, (True, True)),
        (
            True,
            {
                "type": e2ee._BRIDGE_STATE_EVENT,
                "data": {"connected": False, "e2eeConnected": False},
            },
            (False, False),
        ),
    ],
)
def test_second_overflow_after_recovery_preserves_latest_channel_state(
    bridge, listener, encrypted, next_event, expected
):
    observed = []

    @listener.on_message
    def receive(event):
        if event["type"] == "closed":
            bridge._enqueue_event(_recovered(2, encrypted=encrypted))
            bridge._enqueue_event(_message(1))
            bridge._enqueue_event(_message(2))
            return
        observed.append(
            (
                event,
                (listener._connected.is_set(), listener._e2ee_connected.is_set()),
                listener.connection_state,
            )
        )
        if event == _message(1):
            # Đợt tràn thứ hai loại cả tin 2 lẫn thay đổi trạng thái mới.
            bridge._enqueue_event(next_event)
            bridge._enqueue_event(_message(3))
            bridge._enqueue_event(_message(4))
        if event == _message(4):
            listener.stop()

    bridge._enqueue_event({"type": "closed", "data": {"generation": 1}})
    _run_listener(listener)
    status = "connected" if all(expected) else "reconnecting"
    assert observed == [
        (_message(1), (True, encrypted), "connected" if encrypted else "reconnecting"),
        (_message(3), expected, status),
        (_message(4), expected, status),
    ]
    assert bridge.dropped_event_count == 3


@pytest.mark.parametrize("drop_probe", [False, True])
def test_lost_closed_blocks_health_until_handshake(bridge, listener, drop_probe):
    observed = []

    @listener.on_message
    def receive(event):
        observed.append(
            (
                listener.connection_state,
                listener._connected.is_set(),
                listener._e2ee_connected.is_set(),
            )
        )
        listener.stop()

    bridge._enqueue_event({"type": "closed", "data": {"generation": 1}})
    bridge._enqueue_probe_state(
        e2ee._BridgeHealth(True, True, True), bridge._connection_revision
    )
    bridge._enqueue_event(_message(1))
    if drop_probe:
        bridge._enqueue_event(_message(2))
    _run_listener(listener)
    assert observed == [("reconnecting", False, False)]


def test_terminal_wins_over_displaced_handshake(bridge, listener):
    observed = []

    @listener.on_message
    def receive(event):
        observed.append(
            (
                event,
                listener.connection_state,
                listener._connected.is_set(),
                listener._e2ee_connected.is_set(),
            )
        )

    bridge._enqueue_event(_recovered(2))
    bridge._enqueue_event(_message(1))
    bridge._emit_bridge_fatal(reason="auth_required", retries=0)
    with pytest.raises(e2ee.BridgeError, match="authentication"):
        _run_listener(listener)
    assert observed == [(_message(1), "auth_required", False, False)]


def test_probe_from_before_handshake_cannot_override_new_generation(bridge):
    bridge._enqueue_event({"type": "closed", "data": {"generation": 1}})
    before = bridge._connection_revision
    bridge._enqueue_event(_recovered(2, encrypted=False))
    bridge._enqueue_probe_state(e2ee._BridgeHealth(True, True, True), before)
    assert bridge.events.get_nowait()["type"] == "closed"
    assert bridge.events.get_nowait() == _recovered(2, encrypted=False)
    assert bridge.events.empty()


@pytest.mark.parametrize("bad_flag", [1, None, "false"])
def test_invalid_state_flag_does_not_preserve_readiness(bridge, listener, bad_flag):
    observed = []

    @listener.on_message
    def receive(event):
        observed.append(
            (
                listener.connection_state,
                listener._connected.is_set(),
                listener._e2ee_connected.is_set(),
            )
        )
        listener.stop()

    bridge._enqueue_event(
        {
            "type": e2ee._BRIDGE_STATE_EVENT,
            "data": {"connected": bad_flag, "e2eeConnected": True},
        }
    )
    bridge._enqueue_event(_message(1))
    _run_listener(listener)
    assert observed == [("reconnecting", False, True)]


@pytest.mark.parametrize("failure", ["closed", "timeout", "exited"])
@pytest.mark.parametrize(("capacity", "max_attempts"), [(1, 1), (1000, 1), (1000, 2)])
def test_failed_generation_cannot_publish_success(
    bridge, monkeypatch, failure, capacity, max_attempts
):
    bridge.events.maxsize = capacity
    bridge._connect_cfg = {"cookies": {}}
    bridge._reconnect_policy = e2ee.ReconnectPolicy(max_attempts=max_attempts)
    monkeypatch.setattr(bridge._stop_event, "wait", Mock(return_value=False))
    monkeypatch.setattr(bridge, "connect_client", Mock())
    snapshot = bridge._snapshot_process

    def spawn():
        bridge._generation += 1
        bridge._timed_out_generation = None
        bridge._proc = Mock()
        bridge._proc.poll.return_value = None
        return bridge._generation

    def fail_after_snapshot():
        proc, generation = snapshot()
        if generation != 2 or bridge._timed_out_generation == generation:
            return proc, generation
        if failure == "closed":
            proc.poll.return_value = 1
            bridge._mark_generation_exited(proc, generation, bridge._writer_queue)
        elif failure == "timeout":
            bridge._taint_generation(proc, generation)
        else:
            proc.poll.return_value = 1
        return proc, generation

    monkeypatch.setattr(bridge, "_spawn", spawn)
    monkeypatch.setattr(bridge, "_snapshot_process", fail_after_snapshot)
    # Vòng hai hoặc hết ngân sách, hoặc nối lại thành công bằng generation 3.
    assert bridge._recover_process(0) == (max_attempts == 2, 2)
    assert bridge.connect_client.call_count == max_attempts
    events = list(bridge.events.queue)
    if max_attempts == 1:
        assert events[-1]["type"] == "bridge_fatal"
        assert events[-1]["reason"] == "retry_exhausted"
        assert events[-1]["retries"] == 1
    expected = [3] if max_attempts == 2 else []
    assert [
        event["data"]["generation"]
        for event in events
        if event.get("data", {}).get("generationRecovering") is False
    ] == expected
    assert [
        event["data"]["generation"]
        for event in events
        if event["type"] == "potential_message_gap"
    ] == expected


def test_reader_calls_drop_hook_after_releasing_locks(bridge):
    def can_acquire(lock):
        if not lock.acquire(blocking=False):
            return False
        lock.release()
        return True

    snapshots = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def observe(_update):
            snapshots.append(
                [
                    pool.submit(can_acquire, lock).result(timeout=1)
                    for lock in (
                        bridge._state_lock,
                        bridge._event_queue_lock,
                        bridge.events.mutex,
                    )
                ]
            )

        bridge._metrics = BotMetrics(hook=observe)
        bridge._proc.stdout = [
            json.dumps({"event": {**_message(i), "timestamp": i}}).encode()
            for i in range(3)
        ]
        bridge._read_loop(bridge._proc, 1, bridge._writer_queue)
    # Tin thứ ba và event closed cuối cùng khiến queue đầy hai lần.
    assert snapshots == [[True, True, True], [True, True, True]]
