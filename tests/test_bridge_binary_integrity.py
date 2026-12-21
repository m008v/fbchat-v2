"""Kiểm tra cache dùng chung và các lần khởi động bridge hoàn toàn offline."""

from __future__ import annotations

import hashlib
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from _messaging import _bridge_process as rpc
from _messaging import _listening_e2ee as e2ee

_PAYLOAD = b"local test bridge"
_DIGEST = hashlib.sha256(_PAYLOAD).hexdigest()


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("FBCHAT_E2EE_BIN", raising=False)
    monkeypatch.delenv("FBCHAT_E2EE_SHA256", raising=False)
    monkeypatch.setattr(e2ee, "_is_source_checkout", lambda: True)
    monkeypatch.setattr(e2ee, "_default_binary_path", lambda: tmp_path / "build")
    monkeypatch.setattr(e2ee, "_bridge_cache_path", lambda: tmp_path / "cache")
    monkeypatch.setattr(e2ee, "_platform_bridge_asset", lambda: ("asset", "linux"))
    monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {})
    monkeypatch.setattr(e2ee, "_download_bridge", Mock(side_effect=AssertionError))


@pytest.fixture
def popen(monkeypatch: pytest.MonkeyPatch) -> Mock:
    child = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(), stderr=io.BytesIO())
    child.poll.return_value = 0
    launch = Mock(return_value=child)
    monkeypatch.setattr(rpc.subprocess, "Popen", launch)
    return launch


@pytest.mark.parametrize("source", ["override", "source"])
@pytest.mark.parametrize("pin", ["0" * 64, "invalid"])
def test_resolver_rejects_wrong_or_malformed_local_pin(
    monkeypatch: pytest.MonkeyPatch, source: str, pin: str
) -> None:
    binary = e2ee._default_binary_path()
    binary.write_bytes(_PAYLOAD)
    monkeypatch.setenv("FBCHAT_E2EE_SHA256", pin)
    if source == "override":
        monkeypatch.setenv("FBCHAT_E2EE_BIN", str(binary))
    else:
        monkeypatch.setattr(e2ee, "_source_bridge_is_stale", lambda path: False)

    with pytest.raises(RuntimeError, match="SHA-256"):
        e2ee._resolve_binary()
    assert binary.read_bytes() == _PAYLOAD


@pytest.mark.parametrize("failure", ["missing", "malformed", "unreadable", "empty"])
def test_unverifiable_cache_is_never_removed_or_redownloaded(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    cache = e2ee._bridge_cache_path()
    original = b"" if failure == "empty" else _PAYLOAD
    cache.write_bytes(original)
    if failure == "malformed":
        monkeypatch.setenv("FBCHAT_E2EE_SHA256", "invalid")
    if failure in {"unreadable", "empty"}:
        monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    read = Mock(wraps=e2ee._sha256_file)
    if failure == "unreadable":
        read.side_effect = PermissionError("locked")
    monkeypatch.setattr(e2ee, "_sha256_file", read)
    download = Mock()
    monkeypatch.setattr(e2ee, "_download_bridge", download)

    with pytest.raises(PermissionError if failure == "unreadable" else RuntimeError):
        e2ee._resolve_binary()
    download.assert_not_called()
    assert read.call_count == int(failure in {"unreadable", "empty"})
    assert cache.read_bytes() == original


def test_direct_binary_path_checks_pin_before_first_popen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "custom"
    binary.write_bytes(b"unexpected")
    monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    with pytest.raises(RuntimeError, match="SHA-256"):
        e2ee._BridgeProcess(binary)
    popen.assert_not_called()


@pytest.mark.parametrize("alias", ["parent", "hardlink"])
def test_explicit_alias_cannot_bypass_managed_cache_checksum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock, alias: str
) -> None:
    cache = e2ee._bridge_cache_path()
    cache.write_bytes(b"changed")
    monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {"asset": _DIGEST})
    path = tmp_path / "alias"
    if alias == "parent":
        path.mkdir()
        path = path / ".." / cache.name
    else:
        path.hardlink_to(cache)
    assert path.samefile(cache)
    with pytest.raises(RuntimeError, match="SHA-256"):
        e2ee._BridgeProcess(path)
    popen.assert_not_called()


def test_respawn_rejects_custom_file_that_now_aliases_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "custom"
    binary.write_bytes(b"custom build")
    monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {"asset": _DIGEST})
    process = e2ee._BridgeProcess(binary)
    try:
        e2ee._bridge_cache_path().hardlink_to(binary)
        with pytest.raises(RuntimeError, match="SHA-256"):
            process._spawn()
        popen.assert_called_once()
    finally:
        process.close()


def test_unpinned_custom_binary_is_independent_of_release_asset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "self-built"
    binary.write_bytes(_PAYLOAD)
    monkeypatch.setenv("FBCHAT_E2EE_BIN", str(binary))
    monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {"asset": "0" * 64})
    e2ee._BridgeProcess(e2ee._resolve_binary()).close()
    popen.assert_called_once()


def test_live_process_does_not_switch_to_another_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "custom"
    binary.write_bytes(_PAYLOAD)
    monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    process = e2ee._BridgeProcess(binary)
    try:
        replacement = b"another locally built bridge"
        binary.write_bytes(replacement)
        monkeypatch.setenv(
            "FBCHAT_E2EE_SHA256", hashlib.sha256(replacement).hexdigest()
        )
        with pytest.raises(RuntimeError, match="SHA-256"):
            process._spawn()
        popen.assert_called_once()
    finally:
        process.close()


@pytest.mark.parametrize("cache", [False, True], ids=["override", "cache"])
def test_file_changed_between_resolution_and_spawn_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock, cache: bool
) -> None:
    if cache:
        binary = e2ee._bridge_cache_path()
        monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {"asset": _DIGEST})
    else:
        binary = tmp_path / "custom"
        monkeypatch.setenv("FBCHAT_E2EE_BIN", str(binary))
        monkeypatch.setenv("FBCHAT_E2EE_SHA256", f"sha256:{_DIGEST.upper()}")
    binary.write_bytes(_PAYLOAD)
    resolved = e2ee._resolve_binary()
    if cache:
        # A local build appearing now must not turn the selected cache into
        # an unpinned explicit binary.
        e2ee._default_binary_path().write_bytes(b"new build")
    binary.write_bytes(b"changed")

    with pytest.raises(RuntimeError, match="SHA-256"):
        e2ee._BridgeProcess(resolved)
    popen.assert_not_called()


def test_relative_override_keeps_verified_executable_across_chdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "custom"
    binary.write_bytes(_PAYLOAD)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FBCHAT_E2EE_BIN", binary.name)
    monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    resolved = e2ee._resolve_binary()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    e2ee._BridgeProcess(resolved).close()
    assert popen.call_args.args[0] == [str(binary)]
    assert popen.call_args.kwargs["executable"] == str(binary)


def test_respawn_still_checks_freshness_of_unpinned_build(
    monkeypatch: pytest.MonkeyPatch, popen: Mock
) -> None:
    e2ee._default_binary_path().write_bytes(_PAYLOAD)
    monkeypatch.setattr(e2ee, "_source_bridge_is_stale", lambda path: False)
    process = e2ee._BridgeProcess(e2ee._resolve_binary())
    try:
        monkeypatch.setattr(e2ee, "_source_bridge_is_stale", lambda path: True)
        with pytest.raises(RuntimeError, match="cũ hơn mã nguồn"):
            process._spawn()
        popen.assert_called_once()
    finally:
        process.close()


def test_source_stat_io_error_does_not_trigger_network_retries(
    monkeypatch: pytest.MonkeyPatch, popen: Mock
) -> None:
    e2ee._default_binary_path().write_bytes(_PAYLOAD)
    monkeypatch.setattr(e2ee, "_source_bridge_is_stale", lambda path: False)
    process = e2ee._BridgeProcess(e2ee._resolve_binary())
    try:
        monkeypatch.setattr(
            e2ee, "_source_bridge_is_stale", Mock(side_effect=OSError(5, "I/O"))
        )
        with pytest.raises((OSError, RuntimeError)) as error:
            process._spawn()
        assert e2ee._classify_bridge_connection_error(error.value) == "configuration"
        popen.assert_called_once()
    finally:
        process.close()


@pytest.mark.parametrize("source", ["explicit", "cache", "source"])
def test_watchdog_rechecks_original_binary_after_file_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock, source: str
) -> None:
    if source == "cache":
        binary = e2ee._bridge_cache_path()
        monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {"asset": _DIGEST})
    elif source == "source":
        binary = e2ee._default_binary_path()
        monkeypatch.setattr(e2ee, "_source_bridge_is_stale", lambda path: False)
        monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    else:
        binary = tmp_path / "custom"
        monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    binary.write_bytes(_PAYLOAD)
    process = e2ee._BridgeProcess(
        binary if source == "explicit" else e2ee._resolve_binary()
    )
    try:
        process._reader.join(timeout=2)
        assert not process._reader.is_alive()
        process.BASE_BACKOFF = 0
        process.MAX_RETRIES = 2
        monkeypatch.setattr(process, "_validate_contract", Mock(return_value={}))
        monkeypatch.delenv("FBCHAT_E2EE_SHA256", raising=False)
        monkeypatch.setenv("FBCHAT_E2EE_BIN", str(tmp_path / "other"))
        binary.write_bytes(b"changed")
        assert process._recover_process(0) == (False, 1)
        popen.assert_called_once()
        assert process._generation == 1
        assert process._recovery_owner is None
        fatal = list(process.events.queue)[-1]
        assert (fatal["type"], fatal["reason"]) == ("bridge_fatal", "configuration")
    finally:
        process.close()


def test_close_can_cancel_respawn_while_rechecking_checksum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, popen: Mock
) -> None:
    binary = tmp_path / "custom"
    binary.write_bytes(_PAYLOAD)
    monkeypatch.setenv("FBCHAT_E2EE_SHA256", _DIGEST)
    process = e2ee._BridgeProcess(binary)
    reading, release = threading.Event(), threading.Event()
    original = e2ee._sha256_file

    def slow_read(path: Path) -> str:
        reading.set()
        assert release.wait(5)
        return original(path)

    monkeypatch.setattr(e2ee, "_sha256_file", slow_read)
    with ThreadPoolExecutor(max_workers=2) as workers:
        spawn = workers.submit(process._spawn)
        try:
            assert reading.wait(2)
            workers.submit(process.close).result(timeout=2)
        finally:
            release.set()
            process.close()
        with pytest.raises(e2ee.BridgeError, match="closing"):
            spawn.result(timeout=2)
    popen.assert_called_once()
