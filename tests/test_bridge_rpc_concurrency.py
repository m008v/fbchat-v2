"""Kiểm tra nhiều RPC cùng chờ phản hồi trên một tiến trình bridge."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

import pytest

from _bridge_fixture import write_bridge_script
from _messaging import _listening_e2ee as e2ee
from _messaging._bridge_rpc import _PendingRPCs


def test_old_reader_cannot_resolve_or_cancel_another_generations_request():
    pending = _PendingRPCs()
    old_id = pending.next_id()
    old = pending.register(old_id, generation=1)
    current_id = pending.next_id()
    current = pending.register(current_id, generation=2)

    pending.deliver(1, {"id": current_id, "ok": True})
    pending.fail("bridge process exited", generation=1)
    assert old.get_nowait() == {"ok": False, "error": "bridge process exited"}
    assert current.empty()

    reply = {"id": current_id, "ok": True, "data": {"connected": True}}
    pending.deliver(2, reply)
    assert current.get_nowait() == reply
    assert not pending


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[e2ee._BridgeProcess]:
    # Mỗi lệnh gửi phát một sự kiện khi đã đọc xong từ pipe. Chỉ trả ACK
    # khi test yêu cầu, để hủy hoặc đóng đúng lúc các caller đang chờ.
    command = write_bridge_script(
        tmp_path / "batch_bridge.py",
        """
        import json
        import sys

        def reply(rid, data):
            print(json.dumps({"id": rid, "ok": True, "data": data}))

        pending = []
        for line in sys.stdin:
            rpc = json.loads(line)
            rid = rpc["id"]
            method = rpc["method"]
            if method == "sendMessage":
                text = rpc["params"]["text"]
                pending.append((rid, text))
                event = {"type": "received", "timestamp": 0, "data": {"text": text}}
                print(json.dumps({"event": event}))
            elif method == "release":
                for key, text in reversed(pending):
                    reply(float(key), {"messageId": "invalid"})
                    reply(key, {"messageId": text, "deliveryStatus": "acknowledged"})
                    reply(key, {"messageId": "duplicate"})
                reply(rid, {"count": len(pending)})
                pending.clear()
            elif method == "hello":
                reply(rid, {
                    "protocolVersion": 1,
                    "bridgeVersion": sys.argv[1],
                    "capabilities": [
                        "newClient", "connect", "connectE2EE", "isConnected", "events"
                    ],
                })
        """,
    )
    process = e2ee._BridgeProcess(
        Path(command[0]), command=(*command, e2ee._PACKAGE_VERSION)
    )
    try:
        yield process
    finally:
        process.close()


def _received(bridge: e2ee._BridgeProcess) -> str:
    event = bridge.events.get(timeout=5)
    assert event["type"] == "received"
    return event["data"]["text"]


@pytest.fixture
def pending_sends(bridge):
    with ThreadPoolExecutor(max_workers=8) as executor:
        calls = {
            text: executor.submit(
                bridge.call_blocking, "sendMessage", {"text": text}, 15
            )
            for text in (f"msg-{i}" for i in range(8))
        }
        try:
            assert sorted(_received(bridge) for _ in calls) == sorted(calls)
            yield calls
        finally:
            bridge.close()


def test_out_of_order_responses_ignore_duplicate_and_non_integer_ids(
    bridge, pending_sends
):
    assert bridge.call_blocking("release", timeout=5) == {"count": len(pending_sends)}
    for text, call in pending_sends.items():
        assert call.result(timeout=5) == {
            "messageId": text,
            "deliveryStatus": "acknowledged",
        }
    assert not bridge._pending


@pytest.mark.parametrize("action", ["close", "crash"])
def test_pending_sends_fail_without_replay(bridge, pending_sends, action):
    child = bridge._proc
    workers = tuple(bridge._pipe_threads)
    if action == "close":
        bridge.close()
    else:
        child.kill()
    for call in pending_sends.values():
        with pytest.raises(e2ee.BridgeError, match="exited|terminated|closed"):
            call.result(timeout=5)

    if action == "crash":
        bridge.BASE_BACKOFF = 0
        bridge.HEALTH_INTERVAL = 0.02
        bridge.start_watchdog(enable_e2ee=False)
        # Chỉ cơ chế phục hồi được gửi lệnh trong khi đổi tiến trình.
        deadline = monotonic() + 5
        while monotonic() < deadline:
            event = bridge.events.get(timeout=max(0, deadline - monotonic()))
            if event["type"] == "potential_message_gap":
                break
            assert event["type"] in {"closed", e2ee._BRIDGE_STATE_EVENT}
        else:
            pytest.fail("Watchdog chưa khôi phục bridge")
        assert bridge._proc is not child
        assert bridge.call_blocking("release", timeout=5) == {"count": 0}

    assert not bridge._pending
    assert child.poll() is not None
    assert all(stream.closed for stream in (child.stdin, child.stdout, child.stderr))
    assert not any(worker.is_alive() for worker in workers)


@pytest.mark.asyncio
async def test_late_response_after_cancellation_cannot_satisfy_another_send(bridge):
    waiting = asyncio.create_task(
        bridge.call("sendMessage", {"text": "keep"}, timeout=15)
    )
    assert await asyncio.to_thread(_received, bridge) == "keep"
    cancelled = asyncio.create_task(
        bridge.call("sendMessage", {"text": "cancel"}, timeout=15)
    )
    assert await asyncio.to_thread(_received, bridge) == "cancel"
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled

    # Bridge trả ACK của lệnh đã hủy trước lệnh còn chờ.
    assert await bridge.call("release", timeout=5) == {"count": 2}
    assert await waiting == {"messageId": "keep", "deliveryStatus": "acknowledged"}
    assert not bridge._pending
