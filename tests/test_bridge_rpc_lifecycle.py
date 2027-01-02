"""Kiểm tra RPC gặp sự cố trong lúc chuẩn bị gửi yêu cầu cho bridge."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from _bridge_fixture import write_bridge_script
from _messaging import _listening_e2ee as e2ee


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[e2ee._BridgeProcess]:
    command = write_bridge_script(
        tmp_path / "echo.py",
        """
        import json
        import sys

        for line in sys.stdin:
            rpc = json.loads(line)
            print(json.dumps({"id": rpc["id"], "ok": True, "data": rpc["params"]}))
        """,
    )
    process = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        yield process
    finally:
        process.close()


def test_encoding_failure_releases_pending_rpc(bridge):
    class ChangedDuringEncoding(dict):
        def items(self):
            raise RuntimeError("dictionary changed size during iteration")

    with pytest.raises(RuntimeError, match="dictionary changed size"):
        bridge.call_blocking("echo", ChangedDuringEncoding(value=1), timeout=5)

    assert not bridge._pending
    assert bridge.call_blocking("echo", {"value": 2}, timeout=5) == {"value": 2}


def test_enqueue_failure_releases_pending_rpc(bridge, monkeypatch):
    def fail_enqueue(request):
        raise RuntimeError("enqueue failed")

    with monkeypatch.context() as patch:
        patch.setattr(bridge._writer_queue, "put", fail_enqueue)
        with pytest.raises(RuntimeError, match="enqueue failed"):
            bridge.call_blocking("echo", {"value": 1}, timeout=5)

    assert not bridge._pending
    assert bridge.call_blocking("echo", {"value": 2}, timeout=5) == {"value": 2}


@pytest.mark.parametrize("failure", ["child_exit", "write_failure"])
def test_rpc_cannot_join_dead_writer_after_encoding(bridge, monkeypatch, failure):
    encoding = Event()
    resume = Event()

    class PausedDuringEncoding(dict):
        def items(self):
            encoding.set()
            assert resume.wait(10)
            return super().items()

    with ThreadPoolExecutor(max_workers=1) as executor:
        call = executor.submit(
            bridge.call_blocking, "echo", PausedDuringEncoding(value=1), timeout=10
        )
        try:
            assert encoding.wait(5)
            if failure == "child_exit":
                bridge._proc.kill()
                assert bridge.events.get(timeout=5)["type"] == "closed"
            else:
                # Không ghi được byte nào dù tiến trình con vẫn còn sống.
                monkeypatch.setattr(bridge._proc.stdin, "write", lambda data: 0)
                with pytest.raises(e2ee.BridgeError, match="write failed"):
                    bridge.call_blocking("probe", timeout=5)
                assert bridge._proc.poll() is None
            bridge._writer.join(timeout=5)
            assert not bridge._writer.is_alive()
        finally:
            resume.set()

        with pytest.raises(e2ee.BridgeError) as raised:
            call.result(timeout=5)
        assert e2ee._classify_bridge_connection_error(raised.value) == "network"
        assert bridge._writer_queue.empty()
        assert not bridge._pending
