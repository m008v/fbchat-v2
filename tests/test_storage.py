import os
import json
import stat
import subprocess
import traceback
from pathlib import Path
from unittest.mock import patch

import pytest

from _core import _storage as storage_module
from _core._permissions import _private_acl_environment
from _core._storage import EnvSessionStorage, FileSessionStorage, SessionStorageError


def test_file_session_storage(tmp_path):
    filepath = tmp_path / "config.json"
    storage = FileSessionStorage(filepath=str(filepath), key="cookies")

    # Test load when file doesn't exist
    assert storage.load() is None

    # Test save
    storage.save("c_user=123; xs=abc;")
    assert storage.load() == "c_user=123; xs=abc;"

    # Test clear
    storage.clear()
    assert storage.load() is None

    # Test save when file has other data
    with open(filepath, "w") as f:
        json.dump({"other_key": "value"}, f)
    storage.save("c_user=456; xs=def;")
    assert storage.load() == "c_user=456; xs=def;"

    with open(filepath, "r") as f:
        data = json.load(f)
    assert data["other_key"] == "value"
    assert data["cookies"] == "c_user=456; xs=def;"


def test_file_session_storage_clear_missing_file_is_noop(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    FileSessionStorage(str(path)).clear()
    assert not path.exists()


def test_file_session_storage_preserves_other_keys_with_utf8_bom(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.json"
    other = {"admins": ["123"], "label": "Tiếng Việt", "cookies": "leave-alone"}
    path.write_text(
        json.dumps({**other, "session": "old"}, ensure_ascii=False),
        encoding="utf-8-sig",
    )
    storage = FileSessionStorage(str(path), key="session")

    assert storage.load() == "old"
    storage.save("new")
    assert json.loads(path.read_text(encoding="utf-8-sig")) == {
        **other,
        "session": "new",
    }
    storage.clear()
    assert json.loads(path.read_text(encoding="utf-8-sig")) == other


@pytest.mark.parametrize(
    "original",
    [
        pytest.param(b'{"admins":["123"],}', id="invalid-json"),
        pytest.param(b'{"admins":["\xff"]}', id="invalid-utf8"),
        pytest.param(b"", id="empty-file"),
        pytest.param(b'["keep-me"]', id="array"),
        pytest.param(b"null", id="null"),
    ],
)
def test_file_session_storage_refuses_to_replace_invalid_config(
    tmp_path: Path, original: bytes
) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(original)
    storage = FileSessionStorage(str(path))

    assert storage.load() is None
    with pytest.raises(SessionStorageError):
        storage.save("new")
    assert path.read_bytes() == original
    with pytest.raises(SessionStorageError):
        storage.clear()
    assert path.read_bytes() == original


def test_file_session_storage_preserves_config_on_read_error(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    original = b'{"admins":["123"],"cookies":"old"}'
    path.write_bytes(original)
    storage = FileSessionStorage(str(path))

    with patch.object(Path, "open", side_effect=PermissionError("private-detail")):
        assert storage.load() is None
        with pytest.raises(SessionStorageError) as error:
            storage.save("new")
        assert "private-detail" not in str(error.value)
        with pytest.raises(SessionStorageError):
            storage.clear()
    assert path.read_bytes() == original


@pytest.mark.parametrize("operation", ["save", "clear"])
@pytest.mark.parametrize(
    ("owner", "method"),
    [
        (Path, "mkdir"),
        (storage_module.tempfile, "NamedTemporaryFile"),
        (json, "dump"),
        (os, "fsync"),
        (storage_module, "set_private_file_permissions"),
        (os, "replace"),
    ],
)
def test_file_session_storage_write_error_preserves_config(
    tmp_path: Path, operation: str, owner: object, method: str
) -> None:
    path = tmp_path / "private-config.json"
    original = b'{"admins":["123"],"cookies":"old"}'
    path.write_bytes(original)
    storage = FileSessionStorage(str(path))
    failure = OSError(f"private-write-error {path}")

    with (
        patch.object(storage_module, "set_private_file_permissions"),
        patch.object(owner, method, side_effect=failure),
        pytest.raises(SessionStorageError) as error,
    ):
        if operation == "save":
            storage.save("new")
        else:
            storage.clear()

    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
    details = "".join(traceback.format_exception(error.value))
    assert path.name not in details
    assert "private-write-error" not in details


@pytest.mark.parametrize("operation", ["save", "clear"])
def test_file_session_storage_reports_cleanup_failure_without_leaking_paths(
    tmp_path: Path, operation: str
) -> None:
    path = tmp_path / "private-config.json"
    original = b'{"admins":["123"],"cookies":"old"}'
    path.write_bytes(original)
    storage = FileSessionStorage(str(path))

    with (
        patch.object(
            storage_module,
            "set_private_file_permissions",
            side_effect=PermissionError(f"private-acl-error {path}"),
        ),
        patch.object(
            Path, "unlink", side_effect=OSError(f"private-cleanup-error {path}")
        ),
        pytest.raises(SessionStorageError, match="file tạm") as error,
    ):
        if operation == "save":
            storage.save("new")
        else:
            storage.clear()

    assert path.read_bytes() == original
    details = "".join(traceback.format_exception(error.value))
    assert path.name not in details
    assert "private-acl-error" not in details
    assert "private-cleanup-error" not in details
    (leftover,) = tmp_path.glob("*.tmp")
    leftover.unlink()


def test_env_session_storage(monkeypatch):
    storage = EnvSessionStorage(env_var="TEST_FB_COOKIES")

    # Test load when env var doesn't exist
    monkeypatch.delenv("TEST_FB_COOKIES", raising=False)
    assert storage.load() is None

    # Test save
    storage.save("c_user=789; xs=ghi;")
    assert storage.load() == "c_user=789; xs=ghi;"
    assert os.environ["TEST_FB_COOKIES"] == "c_user=789; xs=ghi;"

    # Test clear
    storage.clear()
    assert storage.load() is None
    assert "TEST_FB_COOKIES" not in os.environ


def test_private_acl_environment_drops_parent_powershell_module_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "config.json"
    monkeypatch.setenv("PSModulePath", "pwsh-only-module-path")

    acl_env = _private_acl_environment(target)

    assert not any(key.casefold() == "psmodulepath" for key in acl_env)
    assert acl_env["FBCHAT_PRIVATE_FILE"] == str(target.resolve())


def test_file_storage_secures_temporary_file_before_atomic_replace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "config.json"
    secured_paths: list[Path] = []

    def secure(path: Path) -> None:
        assert path.exists()
        assert path != target
        secured_paths.append(path)
        if os.name != "nt":
            path.chmod(0o600)

    monkeypatch.setattr(storage_module, "set_private_file_permissions", secure)

    FileSessionStorage(str(target)).save("c_user=123; xs=secret;")

    assert len(secured_paths) == 1
    assert target.exists()
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL regression")
def test_file_storage_replacement_keeps_private_windows_acl(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    subprocess.run(
        ["icacls.exe", str(target), "/grant", "*S-1-1-0:(R)"],
        check=True,
        capture_output=True,
        text=True,
    )

    FileSessionStorage(str(target)).save("c_user=123; xs=secret;")

    acl_env = _private_acl_environment(target)
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "(Get-Acl -LiteralPath $env:FBCHAT_PRIVATE_FILE).Access | "
            "ForEach-Object { $_.IdentityReference.Translate("
            "[System.Security.Principal.SecurityIdentifier]).Value }",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=acl_env,
    )
    assert "S-1-1-0" not in result.stdout
