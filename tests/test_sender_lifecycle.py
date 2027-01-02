from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from _messaging import _listening_e2ee as e2ee
from _messaging import _send_e2ee as sender_api


@pytest.fixture
def offline_bridge(monkeypatch):
    """Exercise the listener handshake with a deterministic, offline RPC peer."""

    class OfflineBridge(e2ee._BridgeProcess):
        instances = []
        hello = {
            "protocolVersion": 1,
            "bridgeVersion": e2ee.BRIDGE_RELEASE_VERSION
            or e2ee._expected_package_version(),
            "capabilities": [
                *e2ee._BRIDGE_REQUIRED_CAPABILITIES,
                "structuredConnectionStatus",
                "accountProxy",
            ],
        }
        regular_status = {"connected": True, "e2eeConnected": False}
        paired_status = {"connected": True, "e2eeConnected": True}

        def _spawn(self):
            self.instances.append(self)
            self.calls = []
            self.timeouts = []
            self.closes = 0
            self.step("spawn")
            return 1

        def _generation_requires_replacement(self):
            return False

        def step(self, phase):
            """Hook for synchronizing the worker with the event loop."""

        def _call_blocking_impl(self, method, params, timeout):
            self.calls.append(method)
            self.timeouts.append(timeout)
            paired = "connectE2EE" in self.calls
            if method == "isConnected":
                self.step("E2EE ready" if paired else "regular ready")
                return self.paired_status if paired else self.regular_status
            self.step(method)
            if method == "hello":
                return self.hello
            if method == "connect":
                return {"user": {"id": "101"}}
            return {}

        def close(self):
            self.closes += 1
            self._stop_event.set()
            self.step("close")

    monkeypatch.setattr(sender_api, "_BridgeProcess", OfflineBridge)
    return OfflineBridge


@pytest.mark.parametrize("proxy", [None, "http://127.0.0.1:8080"])
@pytest.mark.parametrize(
    "invalid",
    ["protocolVersion", "bridgeVersion", "events", "structuredConnectionStatus"],
)
def test_reject_incompatible_bridge_before_sending_cookies(
    mock_dataFB, offline_bridge, proxy, invalid
):
    if invalid in offline_bridge.hello:
        offline_bridge.hello[invalid] = "incompatible"
    else:
        offline_bridge.hello["capabilities"].remove(invalid)
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock", proxy=proxy)
    with pytest.raises(e2ee.BridgeStartupError) as error:
        sender.connect()
    assert error.value.phase == "contract"
    (bridge,) = offline_bridge.instances
    assert bridge.calls == ["hello"]
    assert bridge.closes == 1
    assert sender._bridge is None and not sender._connected


@pytest.mark.parametrize("proxy", [None, "http://127.0.0.1:8080"])
@pytest.mark.parametrize(
    ("phase", "connected"),
    [("regular", False), ("E2EE", True), ("E2EE", False)],
)
def test_one_ready_channel_is_insufficient(
    mock_dataFB, offline_bridge, proxy, phase, connected
):
    status = {"connected": connected, "e2eeConnected": not connected}
    if phase == "regular":
        offline_bridge.regular_status = status
    else:
        offline_bridge.paired_status = status
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock", proxy=proxy)
    with pytest.raises(e2ee.BridgeStartupError) as error:
        sender.connect(timeout=0.05)
    assert error.value.phase == f"{phase} ready"
    (bridge,) = offline_bridge.instances
    assert bridge.calls[-1] == "isConnected"
    assert all(0 < timeout <= 0.051 for timeout in bridge.timeouts)
    assert ("connectE2EE" in bridge.calls) == (phase == "E2EE")
    assert bridge.closes == 1
    assert sender._bridge is None and not sender._connected


def test_preflight_failure_does_not_spawn_or_block_retry(mock_dataFB, offline_bridge):
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")
    for invalid in (0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="timeout"):
            sender.connect(timeout=invalid)
    cookie = mock_dataFB["cookieFacebook"]
    mock_dataFB["cookieFacebook"] = cookie.replace("datr=mock_datr", "datr=")
    with pytest.raises(ValueError, match="datr"):
        sender.connect()
    assert offline_bridge.instances == []
    mock_dataFB["cookieFacebook"] = cookie
    with sender:
        assert sender._connected
    assert offline_bridge.instances[0].closes == 1


def test_regular_only_checks_readiness_and_reuses_active_session(
    mock_dataFB, offline_bridge
):
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")
    try:
        assert sender.connect(enable_e2ee=False) == {"user": {"id": "101"}}
        assert sender.connect(enable_e2ee=False) == {"already": True}
        (bridge,) = offline_bridge.instances
        assert sender.bridge is bridge
        assert bridge.calls == ["hello", "newClient", "connect", "isConnected"]
    finally:
        sender.close()
    assert bridge.closes == 1


@pytest.mark.asyncio
async def test_borrowed_listener_survives_sender_cleanup():
    listener = Mock(spec=e2ee.listeningE2EEEvent)
    listener._bridge = Mock(spec=e2ee._BridgeProcess)
    async with sender_api.api(listener=listener) as sender:
        assert sender.bridge is listener._bridge
        with pytest.raises(RuntimeError, match="standalone"):
            await sender.aconnect()
    sender.close()
    listener._bridge.close.assert_not_called()


@pytest.mark.asyncio
async def test_regular_only_cannot_claim_e2ee_readiness(mock_dataFB, offline_bridge):
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")
    sender.connect(enable_e2ee=False)
    (regular,) = offline_bridge.instances
    try:
        with pytest.raises(RuntimeError, match="E2EE"):
            await sender.aconnect()
        assert sender.bridge is regular and regular.closes == 0
        assert "connectE2EE" not in regular.calls
        await sender.aclose()
        async with sender:
            assert regular.closes == 1
            assert sender.bridge.calls[-2:] == ["connectE2EE", "isConnected"]
    finally:
        await sender.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase",
    [
        "spawn",
        "hello",
        "newClient",
        "connect",
        "regular ready",
        "connectE2EE",
        "E2EE ready",
    ],
)
async def test_cancel_async_enter_waits_for_every_handshake_phase(
    mock_dataFB, offline_bridge, phase
):
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    release = threading.Event()
    resumed = threading.Event()

    def pause(bridge, step):
        if step == phase:
            loop.call_soon_threadsafe(reached.set)
            assert release.wait(5)
            resumed.set()

    offline_bridge.step = pause
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")

    async def use_sender():
        async with sender:
            pytest.fail("a cancelled __aenter__ must not enter the context")

    task = asyncio.create_task(use_sender())
    try:
        await asyncio.wait_for(reached.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert resumed.is_set()
        (bridge,) = offline_bridge.instances
        assert bridge.closes == 1
        assert sender._bridge is None and not sender._connected
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_already_done", [False, True])
async def test_cancel_at_final_reply_with_saturated_default_pool(
    mock_dataFB, offline_bridge, monkeypatch, worker_already_done
):
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    release_pool = threading.Event()
    occupied = loop.run_in_executor(None, release_pool.wait)
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")

    def cancel_before_publication(bridge, step):
        if step == "E2EE ready":
            loop.call_soon_threadsafe(task.cancel)

    if worker_already_done:
        # The executor can finish before asyncio wraps its result. Keep the
        # cancellation queued, just as it is when a fast worker wins that race.
        def completed_worker(action):
            result = loop.create_future()
            result.set_result(action())
            return result

        monkeypatch.setattr(sender_api, "run_listener_worker", completed_worker)

    offline_bridge.step = cancel_before_publication
    task = asyncio.create_task(sender.aconnect())
    try:
        done, _ = await asyncio.wait({task}, timeout=2)
        assert task in done and task.cancelled()
        (bridge,) = offline_bridge.instances
        assert bridge.calls[-1] == "isConnected"
        assert bridge.closes == 1
        assert sender._bridge is None and not sender._connected
    finally:
        release_pool.set()
        await asyncio.gather(task, occupied, return_exceptions=True)


@pytest.mark.asyncio
async def test_repeated_cancel_during_async_exit_joins_only_the_owned_bridge(
    mock_dataFB, offline_bridge
):
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    release_pool = threading.Event()
    occupied = loop.run_in_executor(None, release_pool.wait)
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")
    entered, closing = asyncio.Event(), asyncio.Event()
    finish_close = threading.Event()

    def pause(bridge, step):
        if step == "close" and bridge is offline_bridge.instances[0]:
            loop.call_soon_threadsafe(closing.set)
            assert finish_close.wait(5)

    async def use_sender():
        async with sender:
            entered.set()
            await asyncio.Event().wait()

    offline_bridge.step = pause
    task = asyncio.create_task(use_sender())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert sender._bridge is None and not sender._connected
        await asyncio.wait_for(sender.aconnect(), 2)
        original, replacement = offline_bridge.instances
        finish_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert original.closes == 1 and replacement.closes == 0
        assert sender.bridge is replacement
    finally:
        release_pool.set()
        finish_close.set()
        task.cancel()
        await asyncio.gather(task, occupied, return_exceptions=True)
        await sender.aclose()


@pytest.mark.asyncio
async def test_cancel_during_close_preserves_the_replacement_bridge(
    mock_dataFB, offline_bridge
):
    loop = asyncio.get_running_loop()
    sender = sender_api.api(dataFB=mock_dataFB, binary_path="mock")
    for _ in range(8):
        reached = asyncio.Event()
        closing = asyncio.Event()
        resume_worker = threading.Event()
        finish_close = threading.Event()
        index = len(offline_bridge.instances)

        def pause(bridge, step):
            if bridge is not offline_bridge.instances[index]:
                return
            if step == "connectE2EE":
                loop.call_soon_threadsafe(reached.set)
                assert resume_worker.wait(5)
                raise e2ee.BridgeError("late handshake failure")
            if step == "close":
                loop.call_soon_threadsafe(closing.set)
                assert finish_close.wait(5)

        offline_bridge.step = pause
        task = asyncio.create_task(sender.aconnect())
        try:
            await asyncio.wait_for(reached.wait(), 2)
            pending = sender.send("101", "pending", timeout=0.1)
            assert pending["payload"]["error-code"] == "not_connected"
            with pytest.raises(RuntimeError, match="đang kết nối"):
                await sender.aconnect()
            task.cancel()
            await asyncio.wait_for(closing.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            await asyncio.wait_for(sender.aconnect(), 2)
            replacement = sender.bridge
            assert replacement is not offline_bridge.instances[index]
            finish_close.set()
            resume_worker.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            assert offline_bridge.instances[index].closes == 1
            assert sender.bridge is replacement and sender._connected
            assert await sender.aconnect() == {"already": True}
            assert replacement.closes == 0
        finally:
            finish_close.set()
            resume_worker.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await sender.aclose()
