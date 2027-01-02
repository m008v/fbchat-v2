"""Kiểm thử kiến trúc SRP, DAG import và tương thích ngược của cụm module bridge E2EE."""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_MODULES = (
    "_bridge_redaction",
    "_bridge_errors",
    "_bridge_event_queue",
    "_bridge_binary",
    "_bridge_pipes",
    "_bridge_rpc",
    "_bridge_startup",
    "_bridge_process",
    "_bridge_watchdog",
    "_listening_e2ee",
)


def _internal_messaging_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    deps: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            parts = node.module.split(".")
            if "_messaging" in parts:
                idx = parts.index("_messaging")
                if idx + 1 < len(parts):
                    deps.add(parts[idx + 1])
                else:
                    for alias in node.names:
                        deps.add(alias.name)
    return deps


def test_bridge_modules_stay_under_size_limit_and_form_strict_dag() -> None:
    rank = {name: index for index, name in enumerate(BRIDGE_MODULES)}
    for base_dir in (
        ROOT / "src" / "_messaging",
        ROOT / "build" / "fbchat_v2" / "_messaging",
    ):
        for name in BRIDGE_MODULES:
            path = base_dir / f"{name}.py"
            assert path.is_file(), path
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            assert line_count < 1050, f"{path} quá dài ({line_count} dòng)"
            for dep in _internal_messaging_imports(path):
                if dep in rank:
                    message = f"Vi phạm DAG import: {name} phụ thuộc {dep}"
                    assert rank[dep] < rank[name], message


@pytest.mark.parametrize("prefix", ["_messaging", "fbchat_v2._messaging"])
def test_bridge_modules_work_directly_in_source_and_canonical_namespaces(
    prefix: str, tmp_path: Path
) -> None:
    redaction = importlib.import_module(f"{prefix}._bridge_redaction")
    errors = importlib.import_module(f"{prefix}._bridge_errors")
    binary = importlib.import_module(f"{prefix}._bridge_binary")
    process = importlib.import_module(f"{prefix}._bridge_process")
    watchdog = importlib.import_module(f"{prefix}._bridge_watchdog")
    facade = importlib.import_module(f"{prefix}._listening_e2ee")

    # _bridge_redaction
    redacted = redaction._redact_bridge_text(
        '{"cookie":"xs=abc123;","database_id":1,"text":"bí mật"}'
    )
    assert "abc123" not in redacted
    assert "bí mật" not in redacted
    assert redaction._is_valid_bridge_event(
        {"type": "ready", "timestamp": 1, "data": {"isNewSession": False}}
    )
    assert not redaction._is_valid_bridge_event({"type": "ready", "timestamp": -1})

    # _bridge_errors
    conn_err = errors._BridgeConnectionError(
        "auth_failed", retryable=False, permanent=True
    )
    startup_err = errors.BridgeStartupError("contract", conn_err)
    assert errors._classify_bridge_connection_error(startup_err) == "auth_required"

    # _bridge_binary
    assert binary.binary_name().startswith("fbchat-bridge-e2ee")
    assert binary.is_source_checkout() is True
    sample_file = tmp_path / "sample.bin"
    sample_file.write_bytes(b"hello-bridge")
    assert len(binary.sha256_file(sample_file)) == 64

    # _bridge_process + _bridge_watchdog layering & re-exports
    assert issubclass(watchdog._BridgeProcess, process._BridgeRPCProcess)
    assert facade._BridgeProcess is watchdog._BridgeProcess
    assert facade._BridgeRPCProcess is process._BridgeRPCProcess
    assert facade.BridgeError is errors.BridgeError
    assert facade._redact_bridge_text is redaction._redact_bridge_text


@pytest.mark.parametrize("prefix", ["_messaging", "fbchat_v2._messaging"])
def test_facade_monkeypatches_propagate_to_binary_and_contract_check(
    prefix: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    facade = importlib.import_module(f"{prefix}._listening_e2ee")
    binary_mod = importlib.import_module(f"{prefix}._bridge_binary")

    # Monkeypatch version trên facade phải ảnh hưởng tới _validate_contract
    stub = tmp_path / "hello_bridge.py"
    stub.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    print(json.dumps({'id': req['id'], 'ok': True, 'data': {\n"
        "        'protocolVersion': 1,\n"
        "        'bridgeVersion': '9.9.9-test',\n"
        "        'capabilities': ['newClient', 'connect', 'connectE2EE', 'isConnected', 'events'],\n"
        "    }}), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(facade, "BRIDGE_RELEASE_VERSION", "9.9.9-test")
    assert binary_mod.expected_bridge_version(_ns=facade) == "9.9.9-test"

    proc = facade._BridgeProcess(stub, command=[sys.executable, "-u", str(stub)])
    try:
        hello = proc._validate_contract()
        assert hello["bridgeVersion"] == "9.9.9-test"
    finally:
        proc.close()

    # Monkeypatch _download_bridge với chữ ký 1 đối số qua _resolve_binary
    target = tmp_path / "missing-bridge"
    downloaded: list[Path] = []
    monkeypatch.delenv("FBCHAT_E2EE_BIN", raising=False)
    monkeypatch.setattr(facade, "_bridge_binary_for_use", lambda: (target, "cache"))

    def fake_download(path: Path) -> None:
        downloaded.append(path)
        path.write_bytes(b"ok")

    monkeypatch.setattr(facade, "_download_bridge", fake_download)
    assert facade._resolve_binary() == target
    assert downloaded == [target]
