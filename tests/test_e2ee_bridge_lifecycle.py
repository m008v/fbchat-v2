from __future__ import annotations

import asyncio
import io
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import pytest

import main as sample_main
from _bridge_fixture import write_bridge_script
from _messaging import _bridge_process
from _messaging import _listening_e2ee as e2ee
from _messaging import _send_e2ee as e2ee_sender


def _write_bridge_script(tmp_path: Path, source: str) -> tuple[str, ...]:
    return write_bridge_script(tmp_path / "fake_bridge.py", source)


def _assert_pipes_closed(proc: subprocess.Popen[bytes]) -> None:
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        assert stream is not None and stream.closed


def _wait_for_event(
    events: Queue[dict[str, Any]], event_type: str, timeout: float = 3.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"event {event_type!r} was not emitted")
        try:
            event = events.get(timeout=remaining)
        except Empty as error:
            raise AssertionError(f"event {event_type!r} was not emitted") from error
        if event.get("type") == event_type:
            return event


def _wait_for_blocked_writer(bridge: e2ee._BridgeProcess, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        acquired = bridge._write_lock.acquire(blocking=False)
        if not acquired:
            return
        bridge._write_lock.release()
        time.sleep(0.005)
    raise AssertionError("bridge writer did not block")


def _contract_script(
    *,
    bridge_version: str = "2.4.4",
    connected: bool = True,
    e2ee_connected: bool = True,
) -> str:
    return f"""
        import json
        import sys

        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": {bridge_version!r},
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "hello":
                data = hello
            elif method == "isConnected":
                data = {{
                    "connected": {connected!r},
                    "e2eeConnected": {e2ee_connected!r},
                }}
            else:
                data = {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
    """


def test_bridge_subprocess_contract_and_shutdown_are_hermetic(tmp_path: Path) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    proc = bridge._proc
    try:
        hello = bridge._validate_contract()
        assert hello["protocolVersion"] == 1
        assert hello["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()
    assert proc.poll() is not None
    _assert_pipes_closed(proc)


@pytest.mark.parametrize("recover", [False, True], ids=["close", "respawn"])
def test_bridge_releases_pipes_after_child_already_exited(
    tmp_path: Path, recover: bool
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.BASE_BACKOFF = 0
    child = bridge._proc
    try:
        child.kill()
        child.wait(timeout=5)
        if recover:
            assert bridge._recover_process(0) == (True, 1)
            _assert_pipes_closed(child)
            assert bridge._proc is not child
            assert bridge._validate_contract()["protocolVersion"] == 1
    finally:
        bridge.close()
    _assert_pipes_closed(child)
    _assert_pipes_closed(bridge._proc)


def test_terminal_callback_can_close_bridge_from_reader(tmp_path: Path, capsys) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import json, sys

        request = json.loads(sys.stdin.readline())
        print(json.dumps({"id": request["id"], "ok": True, "data": {}}), flush=True)
        event = {"type": "bridge_fatal", "timestamp": 0, "data": {}, "reason": "protocol"}
        print(json.dumps({"event": event}), flush=True)
        sys.stdin.read()
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge._on_terminal = lambda reason: bridge.close()
    try:
        bridge.call_blocking("hello", timeout=5)
        bridge._reader.join(timeout=5)
        assert not bridge._reader.is_alive()
        assert bridge._proc.poll() is not None
        _assert_pipes_closed(bridge._proc)
        assert "stdout read failed" not in capsys.readouterr().err
    finally:
        bridge.close()


def test_bridge_fixture_runs_in_managed_process(tmp_path: Path) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import json
        import os
        import sys

        for raw in sys.stdin:
            request = json.loads(raw)
            response = {"id": request["id"], "ok": True, "data": {"pid": os.getpid()}}
            print(json.dumps(response), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    proc = bridge._proc
    try:
        assert bridge.call_blocking("fixturePid", timeout=3.0)["pid"] == proc.pid
    finally:
        bridge.close()
    assert proc.poll() is not None


def test_bridge_startup_phase_preserves_original_exception(tmp_path: Path) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import json
        import sys

        hello = {
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "hello":
                response = {"id": request["id"], "ok": True, "data": hello}
            elif method == "newClient":
                response = {
                    "id": request["id"],
                    "ok": False,
                    "error": "cookie c_user=123456789; thread_id=987654321 failed",
                }
            else:
                response = {"id": request["id"], "ok": True, "data": {}}
            print(json.dumps(response), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        with pytest.raises(e2ee.BridgeStartupError) as raised:
            bridge.connect_client({"cookies": {}}, enable_e2ee=True)
        assert raised.value.phase == "new client"
        assert isinstance(raised.value.__cause__, e2ee.BridgeError)
        assert "123456789" not in str(raised.value)
        assert "987654321" not in str(raised.value)
    finally:
        bridge.close()


def test_bridge_log_redaction_preserves_diagnostics_without_identifiers() -> None:
    raw = json.dumps(
        {
            "level": "warn",
            "database_id": 1,
            "thread_id": 123456789012345,
            "message_id": "mid.123456789012345",
            "readerId": "opaque-reader",
            "threadName": "private group",
            "new_cursor": "opaque-sync-cursor",
            "data": ["private row"],
            "val": "private value",
            "payload": {"text": "private message"},
            "error": (
                "request https://example.test/path?access_token=secret "
                "for 123456789@msgr with c_user=123456789 failed; "
                '<iq id="short-id"><enc>ciphertext</enc></iq>'
            ),
        }
    )
    redacted = e2ee._redact_bridge_text(raw)
    decoded = json.loads(redacted)
    assert decoded["database_id"] == 1
    assert decoded["thread_id"] == "<redacted>"
    assert decoded["message_id"] == "<redacted>"
    assert decoded["readerId"] == "<redacted>"
    assert decoded["threadName"] == "<redacted>"
    assert decoded["new_cursor"] == "<redacted>"
    assert decoded["data"] == "<redacted>"
    assert decoded["val"] == "<redacted>"
    assert decoded["payload"] == "<redacted>"
    for secret in (
        "123456789012345",
        "123456789@msgr",
        "access_token=secret",
        "c_user=123456789",
        "private message",
        "opaque-sync-cursor",
        "private row",
        "private value",
        "opaque-reader",
        "private group",
        "short-id",
        "ciphertext",
    ):
        assert secret not in redacted


def test_bridge_console_log_redaction_hides_sync_state_and_xml_payload() -> None:
    raw = (
        'new_cursor="opaque-sync-cursor" data=["private", "row"] '
        'val="private value" <iq id="short-id" from="12345@msgr">'
        "<enc>ciphertext</enc></iq>"
    )

    redacted = e2ee._redact_bridge_text(raw)

    for secret in (
        "opaque-sync-cursor",
        "private",
        "row",
        "private value",
        "short-id",
        "12345@msgr",
        "ciphertext",
    ):
        assert secret not in redacted


def test_bridge_console_log_redaction_keeps_database_id_only() -> None:
    raw = (
        '12:00PM DBG Synced database database={"LastAppliedCursor":"opaque",'
        '"SyncParams":"private"} database_id=1'
    )

    redacted = e2ee._redact_bridge_text(raw)

    assert redacted == "12:00PM DBG Synced database database=<redacted> database_id=1"


def test_bridge_event_fallback_redacts_opaque_ids_and_thread_names() -> None:
    raw = (
        '{"id": "mid.opaque", "threadName": "private group", '
        '"readerId": "opaque-reader", "database_id": 1}'
    )

    redacted = e2ee._redact_bridge_text(raw)

    assert "mid.opaque" not in redacted
    assert "private group" not in redacted
    assert "opaque-reader" not in redacted
    assert '"database_id":1' in redacted


@pytest.mark.parametrize("line_size", [63, 64, 65])
def test_bridge_stderr_line_limit_is_in_bytes_and_recovers_after_newline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    line_size: int,
) -> None:
    monkeypatch.setattr(e2ee._BridgeProcess, "MAX_STDERR_LINE_BYTES", 64)
    monkeypatch.setattr(e2ee._BridgeProcess, "STDERR_READ_CHUNK_BYTES", 7)
    command = _write_bridge_script(
        tmp_path,
        f"""
        import sys

        sys.stderr.buffer.write(b"x" * {line_size} + b"\\n")
        sys.stderr.buffer.write(b"ready after oversized\\n")
        sys.stderr.flush()
        {_contract_script()}
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command, log_stderr=True)
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        bridge.close()
        bridge._stderr_thread.join(timeout=2.0)
        assert not bridge._stderr_thread.is_alive()
        logged = capsys.readouterr().err
        assert "[bridge stderr] ready after oversized\n" in logged
        if line_size <= 64:
            assert f"[bridge stderr] {'x' * line_size}\n" in logged
            assert "discarded oversized log line" not in logged
        else:
            assert "xxxxxxx" not in logged
            assert logged.count("discarded oversized log line") == 1
    finally:
        bridge.close()


@pytest.mark.parametrize("trailing_newline", [False, True])
def test_bridge_stderr_preserves_unicode_and_redacts_across_chunk_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    trailing_newline: bool,
) -> None:
    monkeypatch.setattr(e2ee._BridgeProcess, "STDERR_READ_CHUNK_BYTES", 1)
    payload = "đã kết nối 💥 c_user=123456789" + ("\n" if trailing_newline else "")
    command = _write_bridge_script(
        tmp_path,
        f"""
        import sys

        sys.stderr.buffer.write({payload.encode("utf-8")!r})
        sys.stderr.flush()
        {_contract_script()}
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command, log_stderr=True)
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        bridge.close()
        bridge._stderr_thread.join(timeout=2.0)
        assert not bridge._stderr_thread.is_alive()
        logged = capsys.readouterr().err
        assert logged == "[bridge stderr] đã kết nối 💥 c_user=<redacted>\n"
    finally:
        bridge.close()


@pytest.mark.parametrize("log_stderr", [False, True])
@pytest.mark.parametrize("trailing_newline", [False, True])
def test_bridge_stderr_drains_large_secret_lines_without_blocking_rpc(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    log_stderr: bool,
    trailing_newline: bool,
) -> None:
    command = _write_bridge_script(
        tmp_path,
        f"""
        import sys

        sys.stderr.buffer.write(b'{{"access_token":"PRIVATE_PREFIX')
        for _ in range(2048):
            sys.stderr.buffer.write(b"PRIVATE_FRAGMENT" * 256)
        sys.stderr.buffer.write(b'PRIVATE_TAIL"}}')
        if {trailing_newline!r}:
            sys.stderr.buffer.write(b"\\nready after oversized\\n")
        sys.stderr.flush()
        {_contract_script()}
        """,
    )
    bridge = e2ee._BridgeProcess(
        Path(command[0]), command=command, log_stderr=log_stderr
    )
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        bridge.close()
        bridge._stderr_thread.join(timeout=2.0)
        assert not bridge._stderr_thread.is_alive()
        logged = capsys.readouterr().err
        assert "PRIVATE" not in logged
        if log_stderr:
            assert logged.count("discarded oversized log line") == 1
            assert ("ready after oversized" in logged) is trailing_newline
        else:
            assert logged == ""
    finally:
        bridge.close()


def test_bridge_stderr_keeps_draining_after_deeply_nested_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = _write_bridge_script(
        tmp_path,
        f"""
        import sys

        sys.stderr.buffer.write(b"[" * 2000 + b'"PRIVATE"' + b"]" * 2000 + b"\\n")
        sys.stderr.buffer.write(b"ready after malformed\\n")
        sys.stderr.flush()
        {_contract_script()}
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command, log_stderr=True)
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        bridge.close()
        bridge._stderr_thread.join(timeout=2.0)
        assert not bridge._stderr_thread.is_alive()
        logged = capsys.readouterr().err
        assert "PRIVATE" not in logged
        assert logged.count("discarded malformed log line") == 1
        assert "ready after malformed" in logged
    finally:
        bridge.close()


@pytest.mark.parametrize(
    ("failing_method", "phase"),
    [
        ("newClient", "new client"),
        ("connect", "regular connect"),
        ("connectE2EE", "E2EE connect"),
    ],
)
def test_standalone_sender_reaps_bridge_after_handshake_failure(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
    failing_method: str,
    phase: str,
) -> None:
    instances: list[Any] = []

    class FakeBridge(e2ee._BridgeProcess):
        def _spawn(self) -> int:
            self.closed = False
            self.calls: list[str] = []
            instances.append(self)
            return 1

        def _generation_requires_replacement(self) -> bool:
            return False

        def call_blocking(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            timeout: float = 60.0,
        ) -> dict[str, Any]:
            self.calls.append(method)
            if method == failing_method:
                raise e2ee.BridgeError(f"{method} failed")
            if method == "hello":
                return {
                    "protocolVersion": 1,
                    "bridgeVersion": e2ee.BRIDGE_RELEASE_VERSION
                    or e2ee._expected_package_version(),
                    "capabilities": [
                        *e2ee._BRIDGE_REQUIRED_CAPABILITIES,
                        "structuredConnectionStatus",
                    ],
                }
            if method == "connect":
                return {"user": {"id": "10001234567890"}}
            if method == "isConnected":
                return {"connected": True, "e2eeConnected": False}
            return {}

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(e2ee_sender, "_BridgeProcess", FakeBridge)
    sender = e2ee_sender.api(dataFB=mock_dataFB, binary_path="fake-bridge")

    with pytest.raises(
        e2ee.BridgeStartupError, match=f"{failing_method} failed"
    ) as err:
        sender.connect()

    assert err.value.phase == phase
    assert isinstance(err.value.__cause__, e2ee.BridgeError)
    assert len(instances) == 1
    assert instances[0].calls[-1] == failing_method
    assert instances[0].closed is True
    assert sender._bridge is None
    assert sender._connected is False


def test_standalone_sender_exposes_unknown_delivery_without_success() -> None:
    class FakeBridge:
        def call_blocking(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            timeout: float = 60.0,
        ) -> dict[str, Any]:
            assert method == "sendE2EEMessage"
            return {
                "messageId": "mid-timeout",
                "timestampMs": 1_700_000_000_123,
                "deliveryStatus": e2ee.DELIVERY_STATUS_UNKNOWN,
            }

    class FakeListener:
        _bridge = FakeBridge()

    sender = e2ee_sender.api(listener=FakeListener())  # type: ignore[arg-type]

    result = sender.send("2000@msgr", "không được tự gửi lại")

    assert "success" not in result
    assert result["uncertain"] == 1
    assert result["payload"] == {
        "messageID": "mid-timeout",
        "timestamp": 1_700_000_000_123,
        "deliveryStatus": e2ee.DELIVERY_STATUS_UNKNOWN,
        "retryable": False,
    }


def test_bridge_event_queue_drops_oldest_and_reports_redacted_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(e2ee._BridgeProcess, "MAX_EVENT_QUEUE_SIZE", 2)
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        bridge._enqueue_event(
            {"type": "message", "data": {"id": "old", "text": "OLD_SECRET"}}
        )
        second = {
            "type": "message",
            "data": {"id": "second", "text": "SECOND_SECRET"},
        }
        newest = {"type": "ready", "data": {"marker": "NEWEST_SECRET"}}
        bridge._enqueue_event(second)
        bridge._enqueue_event(newest)

        assert bridge.events.qsize() == 2
        assert bridge.events.get_nowait() == second
        assert bridge.events.get_nowait() == newest
        assert bridge.dropped_event_count == 1
        stderr = capsys.readouterr().err
        assert "dropped 1 oldest event" in stderr
        assert "OLD_SECRET" not in stderr
        assert "SECOND_SECRET" not in stderr
        assert "NEWEST_SECRET" not in stderr
    finally:
        bridge.close()


@pytest.mark.parametrize("capacity", [1, 1000])
def test_fatal_ends_bridge_event_stream_even_during_a_burst(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capacity: int
) -> None:
    monkeypatch.setattr(e2ee._BridgeProcess, "MAX_EVENT_QUEUE_SIZE", capacity)
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        bridge._enqueue_event({"type": "ready"})
        bridge._emit_bridge_fatal(reason="retry_exhausted", retries=4)
        for _ in range(1001):
            bridge._enqueue_event({"type": "readReceipt"})
        bridge._emit_bridge_fatal(reason="unknown", retries=0)

        assert bridge.events.qsize() <= capacity
        if capacity > 1:
            assert bridge.events.get_nowait()["type"] == "ready"
        terminal = bridge.events.get_nowait()
        assert terminal["type"] == "bridge_fatal"
        assert terminal["reason"] == "retry_exhausted"
        assert terminal["retries"] == 4
        assert bridge.events.empty()
    finally:
        bridge.close()


@pytest.mark.parametrize(
    ("source", "code", "policy", "reason"),
    [
        ("watchdog", "auth_failed", e2ee.ReconnectPolicy(), "auth_required"),
        ("native", "checkpoint_required", e2ee.ReconnectPolicy(), "auth_required"),
        ("native", "protocol_error", e2ee.ReconnectPolicy(), "protocol"),
        (
            "native",
            "connection_failed",
            e2ee.ReconnectPolicy(enabled=False),
            "retry_disabled",
        ),
        (
            "native",
            "connection_failed",
            e2ee.ReconnectPolicy(max_attempts=0),
            "retry_exhausted",
        ),
    ],
)
def test_busy_listener_observes_terminal_error_despite_receipt_burst(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mock_dataFB: dict[str, Any],
    source: str,
    code: str,
    policy: e2ee.ReconnectPolicy,
    reason: str,
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(
        Path(command[0]), command=command, reconnect_policy=policy
    )
    monkeypatch.setattr(e2ee, "_BridgeProcess", lambda *args, **kwargs: bridge)
    monkeypatch.setattr(bridge, "connect_client", lambda *args, **kwargs: {})
    bridge.HEALTH_INTERVAL = 0.01 if source == "watchdog" else 30
    metrics = e2ee.BotMetrics()
    listener = e2ee.listeningE2EEEvent(
        mock_dataFB, binary_path=command[0], metrics=metrics, reconnect_policy=policy
    )
    busy = threading.Event()
    probe_now = threading.Event()
    release = threading.Event()
    received: list[str] = []
    errors: list[BaseException] = []

    def probe() -> e2ee._BridgeHealth:
        if not probe_now.wait(3):
            raise e2ee.BridgeError("probe never started")
        return e2ee._BridgeHealth(healthy=False, failure_code=code, permanent=True)

    monkeypatch.setattr(bridge, "_probe_health", probe)

    @listener.on_message
    def on_message(event: dict[str, Any]) -> None:
        received.append(event["type"])
        busy.set()
        if not release.wait(5):
            errors.append(TimeoutError("callback was not released"))

    def run() -> None:
        try:
            listener.connect_mqtt_blocking()
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert listener.wait_until_connected(3)
        bridge._enqueue_event({"type": "typing", "data": {}})
        assert busy.wait(3)
        bridge._enqueue_event({"type": "message", "data": {"id": "before-error"}})
        bridge._enqueue_event({"type": "potential_message_gap", "data": {}})
        bridge._enqueue_event({"type": "ready", "data": {}})
        if source == "watchdog":
            watchdog = bridge._watchdog_thread
            assert watchdog is not None
            probe_now.set()
            watchdog.join(3)
            assert not watchdog.is_alive()
        else:
            bridge._enqueue_event(
                {"type": "disconnected", "data": {"failureCode": code}}
            )
        for _ in range(1001):
            bridge._enqueue_event({"type": "readReceipt", "data": {}})
        expected = "auth_required" if reason == "auth_required" else "fatal"
        assert listener.connection_state == expected
        assert metrics.snapshot().connection_state == expected
        assert not listener.wait_until_connected(0)
        release.set()
        worker.join(3)
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], e2ee.BridgeError)
        assert listener.connection_status["reason"] == reason
        expected_events = ["typing", "message", "potential_message_gap", "ready"]
        if source == "native":
            expected_events.append("disconnected")
        assert received == expected_events
        assert bridge._proc.poll() is not None
    finally:
        probe_now.set()
        release.set()
        listener.stop()
        bridge.close()
        worker.join(3)


@pytest.mark.parametrize("phase", ["startup-ok", "startup-network", "watchdog"])
def test_native_terminal_during_rpc_prevents_retry_or_respawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: str
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    policy = e2ee.ReconnectPolicy(initial_delay=0.01, max_attempts=1)
    bridge = e2ee._BridgeProcess(
        Path(command[0]), command=command, reconnect_policy=policy
    )
    first = bridge._proc
    calls: list[str] = []

    def disconnect() -> None:
        bridge._enqueue_event(
            {"type": "disconnected", "data": {"failureCode": "protocol_error"}}
        )

    def rpc(method: str, params: object, timeout: float) -> dict[str, Any]:
        calls.append(method)
        if method == "connect":
            disconnect()
            if phase == "startup-network":
                raise e2ee.BridgeError("connection reset")
        return {"connected": True, "e2eeConnected": True}

    def probe() -> e2ee._BridgeHealth:
        disconnect()
        raise e2ee.BridgeError("health RPC timed out")

    try:
        if phase == "watchdog":
            bridge.HEALTH_INTERVAL = 0.01
            monkeypatch.setattr(bridge, "_probe_health", probe)
            watchdog = bridge.start_watchdog(enable_e2ee=False)
            watchdog.join(3)
            assert not watchdog.is_alive()
        else:
            monkeypatch.setattr(bridge, "_validate_contract", lambda: {})
            monkeypatch.setattr(bridge, "_call_blocking_impl", rpc)
            with pytest.raises(e2ee.BridgeStartupError):
                bridge.connect_client({"cookies": {}}, enable_e2ee=True)
            assert calls == ["newClient", "connect"]
        assert bridge._proc is first
        with pytest.raises(e2ee.BridgeError, match="protocol"):
            bridge.call_blocking("markRead", timeout=1)
    finally:
        bridge.close()


def test_bridge_contract_rejects_wrong_binary_version(tmp_path: Path) -> None:
    command = _write_bridge_script(
        tmp_path, _contract_script(bridge_version="0.0.0-incompatible")
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        with pytest.raises(e2ee.BridgeError, match="version does not match"):
            bridge._validate_contract()
    finally:
        bridge.close()


def test_bridge_reader_ignores_valid_json_that_is_not_an_object(tmp_path: Path) -> None:
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import sys

        sys.stdout.buffer.write(b"\\xff\\n")
        sys.stdout.buffer.flush()
        print(json.dumps([]), flush=True)
        print(json.dumps("diagnostic"), flush=True)
        {_contract_script()}
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        assert bridge._reader.is_alive()
    finally:
        bridge.close()


def test_bridge_reader_rejects_malformed_event_shapes_before_callback_queue(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import json
        import sys

        invalid_envelopes = [
            {"event": "PRIVATE_NON_OBJECT"},
            {"event": {"type": 123, "data": {}, "timestamp": 1}},
            {"event": {"type": "message", "data": ["PRIVATE_LIST"], "timestamp": 1}},
            {"event": {"type": "message", "data": {"text": "PRIVATE"}}},
        ]
        for envelope in invalid_envelopes:
            print(json.dumps(envelope), flush=True)
        valid_event = {"type": "ready", "data": {}, "timestamp": 2}
        print(json.dumps({"event": valid_event}), flush=True)

        for raw in sys.stdin:
            request = json.loads(raw)
            print(
                json.dumps({"id": request["id"], "ok": True, "data": {}}),
                flush=True,
            )
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        assert bridge.call_blocking("barrier") == {}
        assert bridge.events.get(timeout=0.5) == {
            "type": "ready",
            "data": {},
            "timestamp": 2,
        }
        assert bridge.events.empty()
        stderr = capsys.readouterr().err
        assert stderr.count("invalid event shape") == 4
        assert "PRIVATE" not in stderr
    finally:
        bridge.close()


def test_safe_print_escapes_unicode_for_cp1252_console() -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(
        buffer,
        encoding="cp1252",
        errors="strict",
        newline="\n",
        write_through=True,
    )

    e2ee._safe_print("handler raised: lỗi 💥", file=stream)

    logged = buffer.getvalue().decode("cp1252")
    assert "handler raised:" in logged
    assert "\\u1ed7" in logged
    assert "\\U0001f4a5" in logged
    stream.close()


@pytest.mark.parametrize("worker", ["reader", "stderr", "writer"])
def test_bridge_spawn_reaps_process_when_thread_cannot_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, worker: str
) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import time

        while True:
            time.sleep(1)
        """,
    )
    created: list[Any] = []
    real_popen = e2ee.subprocess.Popen
    real_start = threading.Thread.start

    def tracked_popen(*args: Any, **kwargs: Any) -> Any:
        proc = real_popen(*args, **kwargs)
        created.append(proc)
        return proc

    def fail_thread_start(self: threading.Thread) -> None:
        if self.name.startswith(f"bridge-{worker}-"):
            raise RuntimeError("thread runtime unavailable")
        real_start(self)

    monkeypatch.setattr(e2ee.subprocess, "Popen", tracked_popen)
    monkeypatch.setattr(e2ee.threading.Thread, "start", fail_thread_start)

    with pytest.raises(RuntimeError, match="thread runtime unavailable"):
        e2ee._BridgeProcess(Path(command[0]), command=command)

    assert len(created) == 1
    assert created[0].poll() is not None
    _assert_pipes_closed(created[0])


def test_stale_reader_exit_cannot_stop_new_generation_writer(tmp_path: Path) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    old_proc, old_generation = bridge._snapshot_process()
    old_writer_queue = bridge._writer_queue
    try:
        bridge._terminate_process(old_proc, graceful_timeout=0.0)
        _assert_pipes_closed(old_proc)
        new_generation = bridge._spawn()
        assert new_generation == old_generation + 1

        bridge._mark_generation_exited(old_proc, old_generation, old_writer_queue)
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        assert bridge._writer.is_alive()
    finally:
        bridge.close()


def test_bridge_writer_handles_short_raw_pipe_writes(tmp_path: Path) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    raw_stdin = bridge._proc.stdin
    assert raw_stdin is not None

    class ShortWritePipe:
        def write(self, data: Any) -> int:
            chunk = bytes(data[:7])
            written = raw_stdin.write(chunk)
            assert written is not None
            return written

        def flush(self) -> None:
            raw_stdin.flush()

        def close(self) -> None:
            raw_stdin.close()

    bridge._proc.stdin = ShortWritePipe()  # type: ignore[assignment]
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()


@pytest.mark.parametrize(
    "failure",
    [BrokenPipeError("synthetic broken pipe"), OSError("Đường ống đã đóng")],
    ids=["broken-pipe", "localized-oserror"],
)
def test_writer_transport_failure_taints_generation_and_watchdog_recovers(
    tmp_path: Path,
    failure: OSError,
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first_proc = bridge._proc
    raw_stdin = first_proc.stdin
    assert raw_stdin is not None

    class BrokenWritePipe:
        def write(self, data: Any) -> int:
            raise failure

        def flush(self) -> None:
            return None

        def close(self) -> None:
            raw_stdin.close()

    first_proc.stdin = BrokenWritePipe()  # type: ignore[assignment]
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    try:
        with pytest.raises(e2ee.BridgeError, match="write failed") as raised:
            bridge.call_blocking("hello", timeout=0.5)
        assert raised.value.__cause__ is failure
        assert e2ee._classify_bridge_connection_error(raised.value) == "network"
        assert first_proc.poll() is None
        assert not bridge._writer.is_alive()

        started = time.monotonic()
        with pytest.raises(e2ee.BridgeError, match="recovering after an RPC timeout"):
            bridge.call_blocking("must-not-queue", timeout=0.5)
        assert time.monotonic() - started < 0.1

        bridge.start_watchdog(enable_e2ee=False)
        state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        while not isinstance(state.get("data", {}).get("generation"), int):
            state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        assert first_proc.poll() is not None
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()


def test_watchdog_respawns_after_zero_byte_health_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first = bridge._proc
    generation = bridge._generation
    try:
        assert first.stdin is not None
        monkeypatch.setattr(first.stdin, "write", lambda data: 0)
        bridge.HEALTH_INTERVAL = 0.01
        bridge.BASE_BACKOFF = 0.01
        bridge.start_watchdog(enable_e2ee=False)

        event = _wait_for_event(bridge.events, "potential_message_gap")
        assert event["data"]["reason"] == "bridge_respawn"
        assert event["data"]["generation"] == generation + 1
        assert first.poll() is not None
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()


def test_reader_transport_failure_taints_generation_and_watchdog_recovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    real_popen = e2ee.subprocess.Popen
    wrapped_streams: list[Any] = []

    class FailingStdout:
        def __init__(self, raw: Any) -> None:
            self.raw = raw

        def __iter__(self) -> FailingStdout:
            return self

        def __next__(self) -> bytes:
            raise OSError("synthetic stdout failure")

        def close(self) -> None:
            self.raw.close()

    def failing_reader_popen(*args: Any, **kwargs: Any) -> Any:
        proc = real_popen(*args, **kwargs)
        assert proc.stdout is not None
        wrapped = FailingStdout(proc.stdout)
        wrapped_streams.append(wrapped)
        proc.stdout = wrapped
        return proc

    monkeypatch.setattr(e2ee.subprocess, "Popen", failing_reader_popen)
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first_proc = bridge._proc
    monkeypatch.setattr(e2ee.subprocess, "Popen", real_popen)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    try:
        deadline = time.monotonic() + 1.0
        while bridge._timed_out_generation is None and time.monotonic() < deadline:
            time.sleep(0.005)
        assert bridge._timed_out_generation == 1
        assert first_proc.poll() is None

        with pytest.raises(e2ee.BridgeError, match="recovering after an RPC timeout"):
            bridge.call_blocking("must-not-queue", timeout=0.5)

        bridge.start_watchdog(enable_e2ee=False)
        state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        while not isinstance(state.get("data", {}).get("generation"), int):
            state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        assert first_proc.poll() is not None
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()
        for stream in wrapped_streams:
            stream.close()


def test_close_cannot_overtake_an_accepted_writer_enqueue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    command = _write_bridge_script(tmp_path, _contract_script())
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    proc = bridge._proc
    enqueue_entered = threading.Event()
    allow_enqueue = threading.Event()
    original_put = bridge._writer_queue.put

    def barrier_put(item: Any, *args: Any, **kwargs: Any) -> None:
        if item is not None and not enqueue_entered.is_set():
            enqueue_entered.set()
            if not allow_enqueue.wait(2.0):
                raise RuntimeError("test did not release writer enqueue")
        original_put(item, *args, **kwargs)

    monkeypatch.setattr(bridge._writer_queue, "put", barrier_put)
    call_errors: list[BaseException] = []

    def call_hello() -> None:
        try:
            bridge.call_blocking("hello", timeout=1.0)
        except BaseException as exc:
            call_errors.append(exc)

    caller = threading.Thread(target=call_hello)
    closer = threading.Thread(target=bridge.close)
    caller.start()
    try:
        assert enqueue_entered.wait(2.0)
        closer.start()
        time.sleep(0.05)
        assert closer.is_alive()

        allow_enqueue.set()
        caller.join(timeout=2.0)
        closer.join(timeout=2.0)
        assert not caller.is_alive()
        assert not closer.is_alive()
        assert proc.poll() is not None
        assert len(call_errors) <= 1
    finally:
        allow_enqueue.set()
        bridge.close()
        caller.join(timeout=2.0)
        if closer.ident is not None:
            closer.join(timeout=2.0)


def test_watchdog_keeps_contract_valid_idle_bridge_alive(tmp_path: Path) -> None:
    command = _write_bridge_script(
        tmp_path,
        _contract_script(connected=False, e2ee_connected=False),
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    original_proc = bridge._proc
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    bridge.UNHEALTHY_CHECK_LIMIT = 1
    bridge.start_watchdog(enable_e2ee=False)
    try:
        time.sleep(0.15)
        assert bridge._proc is original_proc
        assert original_proc.poll() is None
    finally:
        bridge.close()


def test_malformed_health_payload_stops_as_protocol_failure(
    tmp_path: Path,
) -> None:
    launches = tmp_path / "launches.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys

        launches = pathlib.Path({str(launches)!r})
        previous = launches.read_text(encoding="utf-8").splitlines() if launches.exists() else []
        generation = len(previous) + 1
        with launches.open("a", encoding="utf-8") as handle:
            print(generation, file=handle)
        hello_calls = 0
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "hello":
                hello_calls += 1
                data = [1] if generation == 1 and hello_calls > 1 else hello
            elif method == "isConnected":
                data = {{"connected": False, "e2eeConnected": False}}
            else:
                data = {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first_proc = bridge._proc
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    try:
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
        watchdog = bridge.start_watchdog(enable_e2ee=False)

        fatal = _wait_for_event(bridge.events, "bridge_fatal")
        assert fatal["reason"] == "protocol"
        watchdog.join(timeout=1.0)
        assert not watchdog.is_alive()
        assert first_proc.poll() is None
        assert bridge._proc is first_proc
        assert launches.read_text(encoding="utf-8").splitlines() == ["1"]
    finally:
        bridge.close()


def test_watchdog_does_not_kill_a_valid_long_running_rpc(tmp_path: Path) -> None:
    launches = tmp_path / "launches.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys
        import time

        state = pathlib.Path({str(launches)!r})
        with state.open("a", encoding="utf-8") as handle:
            print("launch", file=handle)
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "slow":
                time.sleep(0.25)
            data = hello if method == "hello" else {{
                "connected": True, "e2eeConnected": False
            }} if method == "isConnected" else {{"finished": True}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.05
    bridge.start_watchdog(enable_e2ee=False)
    try:
        assert bridge.call_blocking("slow", timeout=1.0) == {"finished": True}
        time.sleep(0.1)
        assert len(launches.read_text(encoding="utf-8").splitlines()) == 1
        assert bridge._proc.poll() is None
    finally:
        bridge.close()


def test_watchdog_kills_hung_rpc_and_respawns(tmp_path: Path) -> None:
    launches = tmp_path / "launches.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys
        import time

        state = pathlib.Path({str(launches)!r})
        with state.open("a", encoding="utf-8") as handle:
            print("launch", file=handle)
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "hang":
                time.sleep(3600)
            data = hello if method == "hello" else {{
                "connected": True, "e2eeConnected": True
            }} if method == "isConnected" else {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.02
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    bridge.STABLE_UPTIME = 10.0
    try:
        bridge._validate_contract()
        bridge.start_watchdog(enable_e2ee=False)
        with pytest.raises(e2ee.BridgeError, match="timed out"):
            bridge.call_blocking("hang", timeout=0.05)

        state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        while state.get("data", {}).get("generation") is None:
            state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT)
        assert len(launches.read_text(encoding="utf-8").splitlines()) >= 2
        bridge._validate_contract()
    finally:
        bridge.close()


@pytest.fixture
def large_rpc_params(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    # Encode the first request before starting the 100 ms timeout. Otherwise
    # a busy runner can spend the whole budget in JSON without touching stdin.
    payload = {"payload": "x" * (8 * 1024 * 1024)}
    encode = _bridge_process._encode_request
    line = encode(1, "large", payload, limit=e2ee._BridgeProcess.MAX_RPC_REQUEST_BYTES)

    def encode_request(request_id, method, params, *, limit):
        if request_id == 1 and method == "large" and params is payload:
            assert len(line) <= limit
            return line
        return encode(request_id, method, params, limit=limit)

    monkeypatch.setattr(_bridge_process, "_encode_request", encode_request)
    return payload


def test_blocked_pipe_write_honors_timeout_and_close_is_bounded(
    tmp_path: Path, large_rpc_params: dict[str, str]
) -> None:
    command = _write_bridge_script(
        tmp_path,
        """
        import time

        while True:
            time.sleep(1)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    proc = bridge._proc
    errors: list[BaseException] = []

    def send_large_request() -> None:
        try:
            bridge.call_blocking("large", large_rpc_params, timeout=0.1)
        except BaseException as exc:
            errors.append(exc)

    caller = threading.Thread(target=send_large_request)
    caller.start()
    try:
        _wait_for_blocked_writer(bridge)
        caller.join(timeout=1.0)
        assert not caller.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], e2ee.BridgeError)
        assert "timed out" in str(errors[0])
        assert proc.poll() is None

        retry_started = time.monotonic()
        with pytest.raises(e2ee.BridgeError, match="recovering after an RPC timeout"):
            bridge.call_blocking("must-not-queue", timeout=0.5)
        assert time.monotonic() - retry_started < 0.1

        started = time.monotonic()
        bridge.close()
        assert time.monotonic() - started < 2.0
        assert proc.poll() is not None
        _assert_pipes_closed(proc)
    finally:
        bridge.close()
        caller.join(timeout=1.0)


def test_cancelled_queued_write_taints_generation_and_fails_later_queue(
    tmp_path: Path,
) -> None:
    methods = tmp_path / "methods.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys
        import time

        methods = pathlib.Path({str(methods)!r})
        time.sleep(0.5)
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            with methods.open("a", encoding="utf-8") as handle:
                print(method, file=handle)
            print(json.dumps({{
                "id": request["id"], "ok": True, "data": {{"method": method}}
            }}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first_results: list[dict[str, Any]] = []
    first_errors: list[BaseException] = []
    second_errors: list[BaseException] = []
    third_errors: list[BaseException] = []

    def send_first() -> None:
        try:
            first_results.append(
                bridge.call_blocking(
                    "first",
                    {"payload": "x" * (8 * 1024 * 1024)},
                    timeout=2.0,
                )
            )
        except BaseException as exc:
            first_errors.append(exc)

    def send_second() -> None:
        try:
            bridge.call_blocking("second", timeout=0.15)
        except BaseException as exc:
            second_errors.append(exc)

    def send_third() -> None:
        try:
            bridge.call_blocking("third", timeout=1.0)
        except BaseException as exc:
            third_errors.append(exc)

    first = threading.Thread(target=send_first)
    second = threading.Thread(target=send_second)
    third = threading.Thread(target=send_third)
    first.start()
    try:
        _wait_for_blocked_writer(bridge)
        second.start()
        deadline = time.monotonic() + 1.0
        while bridge._writer_queue.qsize() < 1 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert bridge._writer_queue.qsize() >= 1

        third.start()
        deadline = time.monotonic() + 1.0
        while bridge._writer_queue.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert bridge._writer_queue.qsize() >= 2

        second.join(timeout=1.0)
        assert not second.is_alive()
        assert len(second_errors) == 1
        assert isinstance(second_errors[0], e2ee.BridgeError)
        assert "timed out" in str(second_errors[0])

        first.join(timeout=2.0)
        third.join(timeout=2.0)
        assert not first.is_alive()
        assert not third.is_alive()
        assert first_errors == []
        assert first_results == [{"method": "first"}]
        assert len(third_errors) == 1
        assert isinstance(third_errors[0], e2ee.BridgeError)
        assert "cancelled before bridge write" in str(third_errors[0])
        time.sleep(0.1)
        assert methods.read_text(encoding="utf-8").splitlines() == ["first"]
    finally:
        bridge.close()
        first.join(timeout=2.0)
        if second.ident is not None:
            second.join(timeout=2.0)
        if third.ident is not None:
            third.join(timeout=2.0)


def test_response_timeout_rejects_same_generation_calls_before_watchdog(
    tmp_path: Path,
) -> None:
    methods = tmp_path / "methods.txt"
    ready = tmp_path / "ready.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys

        methods = pathlib.Path({str(methods)!r})
        pathlib.Path({str(ready)!r}).write_text("ready", encoding="utf-8")
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            with methods.open("a", encoding="utf-8") as handle:
                print(method, file=handle)
            if method == "first":
                continue
            print(json.dumps({{
                "id": request["id"], "ok": True, "data": {{"method": method}}
            }}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    try:
        deadline = time.monotonic() + 2.0
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert ready.exists(), "fake bridge did not become ready"
        with pytest.raises(e2ee.BridgeError, match="timed out"):
            bridge.call_blocking("first", timeout=0.05)

        started = time.monotonic()
        with pytest.raises(e2ee.BridgeError, match="recovering after an RPC timeout"):
            bridge.call_blocking("second", timeout=0.5)
        assert time.monotonic() - started < 0.1
        time.sleep(0.1)
        assert methods.read_text(encoding="utf-8").splitlines() == ["first"]
    finally:
        bridge.close()


def test_watchdog_recovers_after_blocked_pipe_write_timeout(
    tmp_path: Path, large_rpc_params: dict[str, str]
) -> None:
    launches = tmp_path / "launches.txt"
    first_ready = tmp_path / "first-ready.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import pathlib
        import sys
        import time

        launches = pathlib.Path({str(launches)!r})
        previous = launches.read_text(encoding="utf-8").splitlines() if launches.exists() else []
        generation = len(previous) + 1
        with launches.open("a", encoding="utf-8") as handle:
            print(generation, file=handle)
        if generation == 1:
            pathlib.Path({str(first_ready)!r}).write_text("ready", encoding="utf-8")
            while True:
                time.sleep(1)
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            data = hello if method == "hello" else {{
                "connected": False, "e2eeConnected": False
            }} if method == "isConnected" else {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    first_proc = bridge._proc
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    errors: list[BaseException] = []

    def send_large_request() -> None:
        try:
            bridge.call_blocking("large", large_rpc_params, timeout=0.1)
        except BaseException as exc:
            errors.append(exc)

    caller = threading.Thread(target=send_large_request)
    deadline = time.monotonic() + 2.0
    while not first_ready.exists() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert first_ready.exists(), "fake bridge did not enter the blocked generation"
    caller.start()
    try:
        _wait_for_blocked_writer(bridge)
        bridge.start_watchdog(enable_e2ee=False)
        caller.join(timeout=1.0)
        assert not caller.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], e2ee.BridgeError)

        state = _wait_for_event(bridge.events, e2ee._BRIDGE_STATE_EVENT, timeout=10.0)
        while not isinstance(state.get("data", {}).get("generation"), int):
            state = _wait_for_event(
                bridge.events, e2ee._BRIDGE_STATE_EVENT, timeout=10.0
            )
        assert first_proc.poll() is not None
        assert bridge._proc is not first_proc
        assert bridge._validate_contract()["bridgeVersion"] == "2.4.4"
    finally:
        bridge.close()
        caller.join(timeout=1.0)


@pytest.mark.parametrize(
    ("replay_error", "expected_retries", "expected_reason"),
    [
        ({"error": "replay rejected"}, 1, "unknown"),
        (
            {"errorCode": "network_disconnected", "retryable": True},
            2,
            "retry_exhausted",
        ),
    ],
)
def test_watchdog_kills_each_failed_replay_before_retry(
    tmp_path: Path,
    replay_error: dict[str, Any],
    expected_retries: int,
    expected_reason: str,
) -> None:
    launches = tmp_path / "launches.txt"
    first_ready = tmp_path / "first-ready.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import os
        import pathlib
        import sys

        state = pathlib.Path({str(launches)!r})
        previous = state.read_text(encoding="utf-8").splitlines() if state.exists() else []
        with state.open("a", encoding="utf-8") as handle:
            print("launch", file=handle)
        count = len(previous) + 1
        if count == 1:
            pathlib.Path({str(first_ready)!r}).write_text("ready", encoding="utf-8")
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            if method == "crash":
                os._exit(12)
            if count > 1 and method == "newClient":
                print(json.dumps({{
                    "id": request["id"], "ok": False, **{replay_error!r}
                }}), flush=True)
                continue
            data = hello if method == "hello" else {{
                "connected": True, "e2eeConnected": False
            }} if method == "isConnected" else {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.BASE_BACKOFF = 0.01
    bridge.MAX_RETRIES = 2
    try:
        deadline = time.monotonic() + 2.0
        while not first_ready.exists() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert first_ready.exists(), "fake bridge did not become ready"
        bridge.start_watchdog(
            connect_cfg={"cookies": {"c_user": "test"}}, enable_e2ee=False
        )
        with pytest.raises(e2ee.BridgeError):
            bridge.call_blocking("crash", timeout=0.5)

        fatal = _wait_for_event(bridge.events, "bridge_fatal")
        assert fatal["reason"] == expected_reason
        assert fatal["retries"] == expected_retries
        assert (
            len(launches.read_text(encoding="utf-8").splitlines())
            == expected_retries + 1
        )
        assert bridge._proc.poll() is not None
    finally:
        bridge.close()


def test_successful_short_lived_respawns_still_exhaust_retry_budget(
    tmp_path: Path,
) -> None:
    launches = tmp_path / "launches.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import os
        import pathlib
        import sys
        import threading

        state = pathlib.Path({str(launches)!r})
        with state.open("a", encoding="utf-8") as handle:
            print("launch", file=handle)
        threading.Timer(0.25, lambda: os._exit(17)).start()
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            data = hello if method == "hello" else {{
                "connected": True, "e2eeConnected": False
            }} if method == "isConnected" else {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.CONNECTION_POLL_INTERVAL = 0.01
    bridge.BASE_BACKOFF = 0.01
    bridge.MAX_RETRIES = 2
    bridge.STABLE_UPTIME = 5.0
    try:
        bridge.start_watchdog(
            connect_cfg={"cookies": {"c_user": "test"}}, enable_e2ee=False
        )
        fatal = _wait_for_event(bridge.events, "bridge_fatal")
        assert fatal["retries"] == 2
        assert len(launches.read_text(encoding="utf-8").splitlines()) == 3
    finally:
        bridge.close()


def test_close_during_backoff_prevents_respawn(tmp_path: Path) -> None:
    launches = tmp_path / "launches.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import os
        import pathlib
        import threading
        import time

        state = pathlib.Path({str(launches)!r})
        with state.open("a", encoding="utf-8") as handle:
            print("launch", file=handle)
        threading.Timer(0.05, lambda: os._exit(19)).start()
        while True:
            time.sleep(1)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.BASE_BACKOFF = 0.25
    watchdog = bridge.start_watchdog(enable_e2ee=False)

    deadline = time.monotonic() + 2.0
    while bridge._proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert bridge._proc.poll() is not None

    bridge.close()
    time.sleep(0.3)
    assert len(launches.read_text(encoding="utf-8").splitlines()) == 1
    assert not watchdog.is_alive()


def test_recovery_gates_external_rpc_and_timeout_covers_gate_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    launches = tmp_path / "launches.txt"
    methods = tmp_path / "methods.txt"
    command = _write_bridge_script(
        tmp_path,
        f"""
        import json
        import os
        import pathlib
        import sys

        launches = pathlib.Path({str(launches)!r})
        previous = launches.read_text(encoding="utf-8").splitlines() if launches.exists() else []
        generation = len(previous) + 1
        with launches.open("a", encoding="utf-8") as handle:
            print(generation, file=handle)
        methods = pathlib.Path({str(methods)!r})
        hello = {{
            "protocolVersion": 1,
            "bridgeVersion": "2.4.4",
            "capabilities": [
                "newClient", "connect", "connectE2EE", "isConnected", "events"
            ],
        }}
        for raw in sys.stdin:
            request = json.loads(raw)
            method = request.get("method")
            with methods.open("a", encoding="utf-8") as handle:
                print(f"{{generation}}:{{method}}", file=handle)
            if generation == 1 and method == "crash":
                os._exit(12)
            if method == "hello":
                data = hello
            elif method == "isConnected":
                data = {{"connected": True, "e2eeConnected": False}}
            elif method == "external":
                data = {{"external": True}}
            else:
                data = {{}}
            print(json.dumps({{"id": request["id"], "ok": True, "data": data}}), flush=True)
        """,
    )
    bridge = e2ee._BridgeProcess(Path(command[0]), command=command)
    bridge.HEALTH_INTERVAL = 0.01
    bridge.HEALTH_RPC_TIMEOUT = 0.5
    bridge.CONNECTION_POLL_INTERVAL = 0.01
    bridge.BASE_BACKOFF = 0.01
    connect_cfg = {"cookies": {"c_user": "test"}}
    recovery_spawned = threading.Event()
    allow_replay = threading.Event()
    original_spawn = bridge._spawn

    def pause_after_spawn() -> int:
        generation = original_spawn()
        if generation > 1:
            recovery_spawned.set()
            if not allow_replay.wait(2.0):
                raise RuntimeError("test did not release bridge replay")
        return generation

    monkeypatch.setattr(bridge, "_spawn", pause_after_spawn)
    rpc_results: list[dict[str, Any]] = []
    rpc_errors: list[BaseException] = []

    def call_external() -> None:
        try:
            rpc_results.append(bridge.call_blocking("external", timeout=1.0))
        except BaseException as exc:
            rpc_errors.append(exc)

    caller = threading.Thread(target=call_external)
    try:
        bridge.connect_client(connect_cfg, enable_e2ee=False)
        bridge.start_watchdog(connect_cfg=connect_cfg, enable_e2ee=False)
        with pytest.raises(e2ee.BridgeError):
            bridge.call_blocking("crash", timeout=0.5)
        assert recovery_spawned.wait(2.0)

        started = time.monotonic()
        with pytest.raises(e2ee.BridgeError, match="bridge availability"):
            bridge.call_blocking("tooEarly", timeout=0.05)
        assert time.monotonic() - started < 0.5

        caller.start()
        time.sleep(0.1)
        assert caller.is_alive()
        generation_two = methods.read_text(encoding="utf-8").splitlines()
        assert "2:tooEarly" not in generation_two
        assert "2:external" not in generation_two

        allow_replay.set()
        caller.join(timeout=2.0)
        assert not caller.is_alive()
        assert rpc_errors == []
        assert rpc_results == [{"external": True}]

        generation_two = [
            line.removeprefix("2:")
            for line in methods.read_text(encoding="utf-8").splitlines()
            if line.startswith("2:")
        ]
        expected_order = ["hello", "newClient", "connect", "isConnected", "external"]
        positions = [generation_two.index(method) for method in expected_order]
        assert positions == sorted(positions)
    finally:
        allow_replay.set()
        bridge.close()
        if caller.ident is not None:
            caller.join(timeout=2.0)


class _StartupListener:
    def __init__(
        self,
        readiness_error: BaseException | None = None,
        *,
        ready: bool = False,
    ) -> None:
        self.readiness_error = readiness_error
        self.ready = ready
        self.stopped = False
        self.stop_calls = 0
        self.startup_timeout = 375.0

    def on_message(self, callback: Any) -> None:
        self.callback = callback

    async def connect_mqtt(self) -> None:
        while not self.stopped:
            await asyncio.sleep(0)

    def wait_until_connected(self, timeout: float, *, require_e2ee: bool) -> bool:
        assert timeout == self.startup_timeout
        assert require_e2ee is True
        if self.readiness_error is not None:
            raise self.readiness_error
        return self.ready

    def stop(self) -> None:
        self.stop_calls += 1
        self.stopped = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "readiness_error",
    [None, RuntimeError("handshake failed")],
    ids=["timeout", "handshake-error"],
)
async def test_bot_cleans_up_listener_when_startup_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
    readiness_error: BaseException | None,
) -> None:
    listener = _StartupListener(readiness_error)
    monkeypatch.setattr(
        sample_main, "listeningE2EEEvent", lambda data, **options: listener
    )
    bot = sample_main.SimpleBot(mock_dataFB)

    with pytest.raises(RuntimeError):
        await bot.run()

    assert listener.stopped is True
    assert listener.stop_calls == 1
    assert not [
        task
        for task in asyncio.all_tasks()
        if task is not asyncio.current_task()
        and task.get_name() == "fbchat-e2ee-listener"
    ]


@pytest.mark.asyncio
async def test_bot_cancellation_propagates_after_listener_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
) -> None:
    listener = _StartupListener(ready=True)
    monkeypatch.setattr(
        sample_main, "listeningE2EEEvent", lambda data, **options: listener
    )
    bot = sample_main.SimpleBot(mock_dataFB)
    task = asyncio.create_task(bot.run())
    for _ in range(100):
        if hasattr(listener, "callback"):
            break
        await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert listener.stopped is True
    assert listener.stop_calls == 1


def test_listener_fails_closed_and_reaps_bridge_on_e2ee_startup_error(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
    tmp_path: Path,
) -> None:
    binary = tmp_path / "bridge"
    binary.write_bytes(b"placeholder")

    class FailingBridge:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.closed = False

        def connect_client(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise e2ee.BridgeError("E2EE handshake rejected")

        def close(self) -> None:
            self.closed = True

    created: list[FailingBridge] = []

    def create_bridge(*args: Any, **kwargs: Any) -> FailingBridge:
        bridge = FailingBridge()
        created.append(bridge)
        return bridge

    monkeypatch.setattr(e2ee, "_resolve_binary", lambda: binary)
    monkeypatch.setattr(e2ee, "_BridgeProcess", create_bridge)
    listener = e2ee.listeningE2EEEvent(mock_dataFB)

    with pytest.raises(e2ee.BridgeError, match="handshake rejected"):
        listener.connect_mqtt_blocking()

    assert created and created[0].closed is True
    assert listener._startup_done.is_set()
    assert not listener._connected.is_set()
    assert not listener._e2ee_connected.is_set()
    with pytest.raises(e2ee.BridgeError, match="handshake rejected"):
        listener.wait_until_connected(0.1, require_e2ee=True)


def test_listener_is_single_use_across_concurrent_start_and_restart(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
    tmp_path: Path,
) -> None:
    binary = tmp_path / "bridge"
    binary.write_bytes(b"placeholder")
    connect_started = threading.Event()
    allow_connect = threading.Event()

    class BlockingBridge:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.events: Queue[dict[str, Any]] = Queue()
            self.closed = False

        def connect_client(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            connect_started.set()
            if not allow_connect.wait(2.0):
                raise RuntimeError("test did not release listener startup")
            return {"user": {"name": "Test", "id": "1"}}

        def start_watchdog(self, *args: Any, **kwargs: Any) -> None:
            return None

        def close(self) -> None:
            self.closed = True

    created: list[BlockingBridge] = []

    def create_bridge(*args: Any, **kwargs: Any) -> BlockingBridge:
        bridge = BlockingBridge()
        created.append(bridge)
        return bridge

    monkeypatch.setattr(e2ee, "_resolve_binary", lambda: binary)
    monkeypatch.setattr(e2ee, "_BridgeProcess", create_bridge)
    listener = e2ee.listeningE2EEEvent(mock_dataFB, enable_e2ee=False)
    run_errors: list[BaseException] = []

    def run_listener() -> None:
        try:
            listener.connect_mqtt_blocking()
        except BaseException as exc:
            run_errors.append(exc)

    thread = threading.Thread(target=run_listener)
    thread.start()
    try:
        assert connect_started.wait(2.0)
        with pytest.raises(RuntimeError, match="single-use"):
            listener.connect_mqtt_blocking()

        allow_connect.set()
        assert listener._startup_done.wait(2.0)
        listener.stop()
        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert run_errors == []
        assert len(created) == 1
        assert created[0].closed is True

        with pytest.raises(RuntimeError, match="single-use"):
            listener.connect_mqtt_blocking()
    finally:
        allow_connect.set()
        listener.stop()
        thread.join(timeout=2.0)


def test_listener_never_publishes_ready_if_stopped_during_watchdog_start(
    monkeypatch: pytest.MonkeyPatch,
    mock_dataFB: dict[str, Any],
    tmp_path: Path,
) -> None:
    binary = tmp_path / "bridge"
    binary.write_bytes(b"placeholder")
    watchdog_started = threading.Event()
    allow_watchdog = threading.Event()

    class BlockingWatchdogBridge:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.events: Queue[dict[str, Any]] = Queue()
            self.closed = False

        def connect_client(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"user": {"name": "Test", "id": "1"}}

        def start_watchdog(self, *args: Any, **kwargs: Any) -> None:
            watchdog_started.set()
            if not allow_watchdog.wait(2.0):
                raise RuntimeError("test did not release watchdog startup")

        def close(self) -> None:
            self.closed = True

    bridge = BlockingWatchdogBridge()
    monkeypatch.setattr(e2ee, "_resolve_binary", lambda: binary)
    monkeypatch.setattr(e2ee, "_BridgeProcess", lambda *args, **kwargs: bridge)
    listener = e2ee.listeningE2EEEvent(mock_dataFB, enable_e2ee=False)
    run_errors: list[BaseException] = []

    def run_listener() -> None:
        try:
            listener.connect_mqtt_blocking()
        except BaseException as exc:
            run_errors.append(exc)

    thread = threading.Thread(target=run_listener)
    thread.start()
    try:
        assert watchdog_started.wait(2.0)
        assert not listener._connected.is_set()
        assert not listener._startup_done.is_set()

        listener.stop()
        assert listener.wait_until_connected(0.1) is False
        allow_watchdog.set()
        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert len(run_errors) == 1
        assert isinstance(run_errors[0], e2ee.BridgeError)
        assert bridge.closed is True
        assert not listener._connected.is_set()
        assert not listener._e2ee_connected.is_set()
    finally:
        allow_watchdog.set()
        listener.stop()
        thread.join(timeout=2.0)


def test_listener_state_flags_follow_bridge_events(mock_dataFB: dict[str, Any]) -> None:
    class FakeBridge:
        def __init__(self) -> None:
            self.events: Queue[dict[str, Any]] = Queue()
            self.closed = False

        def close(self) -> None:
            self.closed = True

    bridge = FakeBridge()
    for event in (
        {"type": "ready", "data": {}},
        {"type": "e2eeConnected", "data": {}},
        {"type": "disconnected", "data": {"isE2EE": True}},
        {"type": "bridge_fatal", "error": "test"},
    ):
        bridge.events.put(event)

    listener = e2ee.listeningE2EEEvent(mock_dataFB)
    listener._bridge = bridge  # type: ignore[assignment]
    snapshots: list[tuple[str, bool, bool]] = []
    listener.on_message(
        lambda event: snapshots.append(
            (
                str(event["type"]),
                listener._connected.is_set(),
                listener._e2ee_connected.is_set(),
            )
        )
    )

    with pytest.raises(e2ee.BridgeError, match=r"watchdog stopped \(unknown\)"):
        listener._poll_loop(bridge)  # type: ignore[arg-type]

    assert snapshots == [
        ("ready", True, False),
        ("e2eeConnected", True, True),
        ("disconnected", True, False),
    ]
    assert bridge.closed is True
    assert not listener._connected.is_set()
    assert not listener._e2ee_connected.is_set()


@pytest.mark.parametrize("phase", ["startup", "regular", "e2ee", "terminal"])
def test_listener_stop_wakes_all_readiness_waiters(
    mock_dataFB: dict[str, Any], phase: str
) -> None:
    listener = e2ee.listeningE2EEEvent(mock_dataFB)
    if phase != "startup":
        listener._startup_done.set()
        listener._set_ready_flags(regular=phase != "regular")
    started = threading.Barrier(3)

    def await_connection() -> bool:
        started.wait(timeout=2)
        return listener.wait_until_connected(3, require_e2ee=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        waiters = [pool.submit(await_connection) for _ in range(2)]
        started.wait(timeout=2)
        assert not wait(waiters, timeout=0.05).done
        if phase == "terminal":
            listener._latch_terminal("auth_required")
        else:
            listener.stop()
        for waiter in waiters:
            assert waiter.result(timeout=1) is False
        assert listener.wait_until_connected(0, require_e2ee=True) is False


def test_listener_waits_for_reconnect_after_startup(
    mock_dataFB: dict[str, Any],
) -> None:
    listener = e2ee.listeningE2EEEvent(mock_dataFB)
    listener._startup_done.set()
    listener._connected.clear()
    listener._e2ee_connected.clear()

    def publish_reconnect() -> None:
        time.sleep(0.05)
        listener._set_ready_flags(regular=True)
        time.sleep(0.05)
        listener._set_ready_flags(e2ee=True)

    publisher = threading.Thread(target=publish_reconnect)
    publisher.start()
    try:
        started = time.monotonic()
        assert listener.wait_until_connected(1.0, require_e2ee=True) is True
        assert time.monotonic() - started >= 0.09
    finally:
        publisher.join(timeout=1.0)
