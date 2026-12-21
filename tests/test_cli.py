from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx
import pytest

from fbchat_v2 import _starter, cli
from fbchat_v2._core._session_config import open_session_storage
from fbchat_v2._core._storage import SessionStorageError
from fbchat_v2._core._traffic import TransportError


@pytest.fixture
def cli_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for setting in (
        "FB_SESSION_KEY",
        "FB_SESSION_FILE",
        "FB_HTTP_PROXY",
        "FB_CHAT_JID",
        "FBCHAT_E2EE_BIN",
        "FBCHAT_E2EE_SHA256",
    ):
        monkeypatch.delenv(setting, raising=False)
    return tmp_path


def test_init_creates_standalone_entrypoint_and_preserves_existing_directory(
    cli_workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init", "my-bot"]) == 0
    project = cli_workspace / "my-bot"
    assert {item.name for item in project.iterdir()} == {
        "bot.py",
        "README.md",
        "requirements.txt",
        ".gitignore",
    }
    story = (project / "bot.py").read_text(encoding="utf-8")
    compile(story, "bot.py", "exec")
    assert (project / ".gitignore").read_text(encoding="utf-8").startswith(".state/")
    assert cli.main(["init", "my-bot"]) == 1
    assert (project / "bot.py").read_text(encoding="utf-8") == story
    assert "đã tồn tại" in capsys.readouterr().err


def test_windows_bridge_detection_without_processor_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr("platform.machine", lambda: "")
    monkeypatch.setattr("sysconfig.get_platform", lambda: "win-amd64")
    assert cli.bridge._platform_bridge_asset() == (
        "fbchat-bridge-e2ee-windows-amd64.exe",
        "windows",
    )


@pytest.mark.parametrize("manifest_fault", [None, "bad-digest", "duplicate"])
def test_bridge_install_checks_pinned_manifest_and_uses_runtime_cache(
    cli_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    manifest_fault: str | None,
) -> None:
    bridge = cli.bridge
    bridge_bytes = b"mock released bridge"
    digest = hashlib.sha256(bridge_bytes).hexdigest()
    release = "9.8.7"
    binary_name = "fbchat-bridge-e2ee-windows-amd64.exe"
    download_root = f"https://github.com/m008v/fbchat-v2/releases/download/v{release}"
    assets = [
        {
            "name": name,
            "browser_download_url": f"{download_root}/{name}",
        }
        for name in (binary_name, "SHA256SUMS")
    ]
    assets[0]["digest"] = f"sha256:{digest}"
    manifest_digest = "0" * 64 if manifest_fault == "bad-digest" else digest
    manifest = f"{manifest_digest}  {binary_name}\n"
    if manifest_fault == "duplicate":
        manifest += manifest
    urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        urls.append(url)
        if url.endswith(f"/releases/tags/v{release}"):
            return httpx.Response(
                200, json={"tag_name": f"v{release}", "assets": assets}
            )
        if url == f"{download_root}/SHA256SUMS":
            return httpx.Response(200, content=manifest.encode("ascii"))
        assert url == f"{download_root}/{binary_name}"
        return httpx.Response(200, content=bridge_bytes)

    target = cli_workspace / "cache" / "bridge.exe"
    monkeypatch.setattr(bridge, "_PACKAGE_VERSION", release)
    monkeypatch.setattr(bridge, "BRIDGE_RELEASE_VERSION", release)
    monkeypatch.setattr(bridge, "BRIDGE_SHA256", {binary_name: digest})
    monkeypatch.setattr(
        bridge, "_platform_bridge_asset", lambda: (binary_name, "windows")
    )
    monkeypatch.setattr(bridge, "_bridge_cache_path", lambda: target)
    monkeypatch.setattr(
        bridge, "_default_binary_path", lambda: cli_workspace / "missing"
    )
    monkeypatch.setattr(bridge, "_is_source_checkout", lambda: True)

    with httpx.Client(
        transport=httpx.MockTransport(respond), trust_env=False
    ) as client:
        monkeypatch.setattr(bridge.httpx, "get", client.get)
        monkeypatch.setattr(bridge.httpx, "stream", client.stream)
        if manifest_fault:
            target.parent.mkdir()
            target.write_bytes(b"existing cache")
            assert cli.main(["bridge", "install"]) == 1
            assert target.read_bytes() == b"existing cache"
            assert len(urls) == 2
            assert "SHA256SUMS" in capsys.readouterr().err
        else:
            assert cli.main(["bridge", "install"]) == 0
            assert target.read_bytes() == bridge_bytes
            assert bridge._resolve_binary() == target
            assert cli.main(["bridge", "install"]) == 0
            assert len(urls) == 3
        assert not list(target.parent.glob("*.download"))


def test_login_reuses_the_challenge_and_saves_verified_encrypted_session(
    cli_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cookie = "c_user=100; xs=fixture-cookie-only; datr=device; fr=browser; "
    calls: list[str] = []

    async def login_request(self: object, form: dict[str, object]) -> dict[str, object]:
        credentials_type = str(form["credentials_type"])
        calls.append(credentials_type)
        if credentials_type == "password":
            return {
                "error": {
                    "error_subcode": 1348162,
                    "error_data": {"uid": "100", "login_first_factor": "challenge"},
                }
            }
        assert form["twofactor_code"] == "123456"
        assert form["first_factor"] == "challenge"
        return {
            "session_cookies": [
                {"name": "c_user", "value": "100"},
                {"name": "xs", "value": "fixture-cookie-only"},
                {"name": "datr", "value": "device"},
                {"name": "fr", "value": "browser"},
            ]
        }

    async def validate(cookies: str) -> dict[str, str]:
        assert cookies == cookie
        return {"FacebookID": "100", "cookieFacebook": cookies, "fb_dtsg": "fresh"}

    secrets = iter(("mock-password", "123456"))
    monkeypatch.setattr("builtins.input", lambda _: "user@example.invalid")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: next(secrets))
    monkeypatch.setattr(cli.loginFacebook, "_login_async", login_request)
    monkeypatch.setattr(cli, "dataGetHome", validate)
    assert cli.main(["login"]) == 0
    assert calls == ["password", "two_factor"]
    storage = open_session_storage()
    assert storage.load() == cookie
    assert b"fixture-cookie-only" not in storage.filepath.read_bytes()
    assert (cli_workspace / "config" / "fbchat-v2" / "keys").is_dir()
    captured = capsys.readouterr()
    for secret in (cookie, "mock-password", "123456", "fixture-cookie-only"):
        assert secret not in captured.out + captured.err


@pytest.mark.parametrize("expired", [False, True])
def test_doctor_validates_live_session_without_rewriting_saved_file(
    cli_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    expired: bool,
) -> None:
    path = cli_workspace / "bridge"
    path.write_bytes(b"configured test binary")
    if os.name != "nt":
        path.chmod(0o700)
    monkeypatch.setenv("FBCHAT_E2EE_BIN", str(path))
    monkeypatch.setenv(
        "FBCHAT_E2EE_SHA256", hashlib.sha256(path.read_bytes()).hexdigest()
    )
    cookie = "c_user=100; xs=fixture-cookie; datr=device; fr=browser;"
    storage = open_session_storage(create_key=True)
    storage.save(cookie)
    original = storage.filepath.read_bytes()

    async def probe(proxy: str | None) -> None:
        assert proxy is None

    async def validate(cookies: str) -> dict[str, str]:
        assert cookies == cookie
        if expired:
            raise TransportError("auth_required")
        return {"FacebookID": "100", "cookieFacebook": cookies}

    monkeypatch.setattr(cli, "_probe_meta", probe)
    monkeypatch.setattr(cli, "dataGetHome", validate)
    assert cli.main(["doctor"]) == int(expired)
    assert storage.filepath.read_bytes() == original
    output = capsys.readouterr().out
    for label in ("Python", "Go bridge", "Meta HTTPS"):
        assert f"[OK] {label}" in output
    assert f"[{'FAIL' if expired else 'OK'}] Phiên Facebook" in output
    if not expired:
        assert "[OK] Cookie cho bot mẫu" in output
    assert cookie not in output


@pytest.mark.parametrize("extra", ["", "fr=present;", "datr=present; fr= ;"])
def test_doctor_distinguishes_http_from_starter_readiness(
    cli_workspace, monkeypatch, capsys, extra
):
    cookie = "c_user=100; xs=http-only-private; " + extra
    storage = open_session_storage(create_key=True)
    storage.save(cookie)
    original = storage.filepath.read_bytes()

    async def available(proxy):
        return True

    async def validate(cookies):
        return {"FacebookID": "100", "cookieFacebook": cookies}

    monkeypatch.setattr(cli, "_check_bridge", lambda: True)
    monkeypatch.setattr(cli, "_check_meta", available)
    monkeypatch.setattr(cli, "dataGetHome", validate)
    assert cli.main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert "[OK] Phiên Facebook" in output
    assert "[FAIL] Cookie cho bot mẫu" in output
    assert "http-only-private" not in output
    assert storage.filepath.read_bytes() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [True, False])
async def test_login_checks_starter_before_writing_storage(
    cli_workspace, monkeypatch, existing
):
    if existing:
        storage = open_session_storage(create_key=True)
        storage.save("c_user=101; xs=previous; datr=test; fr=test;")
        original = storage.filepath.read_bytes()

    async def login(self, **kwargs):
        return {"success": {"setCookies": "c_user=100; xs=private;"}}

    async def validate(cookies):
        return {"FacebookID": "100", "cookieFacebook": cookies}

    monkeypatch.setattr(cli.loginFacebook, "main", login)
    monkeypatch.setattr(cli, "dataGetHome", validate)
    with pytest.raises(cli.CLIError, match="bot mẫu") as failure:
        await cli._login_and_save("example", "unused")
    assert "private" not in str(failure.value)
    if existing:
        assert storage.filepath.read_bytes() == original
    else:
        assert not (cli_workspace / ".state" / "session.enc").exists()
        assert not (cli_workspace / "config" / "fbchat-v2" / "keys").exists()


@pytest.mark.parametrize(
    "failure", [RuntimeError("missing digest"), OSError("hidden-path")]
)
def test_install_does_not_download_over_unverifiable_cache(
    cli_workspace, monkeypatch, capsys, failure
):
    binary = cli_workspace / "cache.exe"
    binary.write_bytes(b"cached bridge")

    def fail_verification(_):
        raise failure

    def unexpected_download(*args, **kwargs):
        pytest.fail("verification unavailable, no replacement allowed")

    monkeypatch.setattr(cli.bridge, "_bridge_cache_path", lambda: binary)
    monkeypatch.setattr(cli.bridge, "_verify_managed_binary", fail_verification)
    monkeypatch.setattr(cli.bridge, "_download_bridge", unexpected_download)
    assert cli.main(["bridge", "install"]) == 1
    assert binary.read_bytes() == b"cached bridge"
    assert "hidden-path" not in capsys.readouterr().err


def test_install_does_not_replace_cache_after_stat_failure(
    cli_workspace, monkeypatch, capsys
):
    binary = cli_workspace / "cached.exe"
    binary.write_bytes(b"verified by another installation")
    real_stat = Path.stat

    def denied(path, *args, **kwargs):
        if path == binary:
            raise PermissionError("private-path")
        return real_stat(path, *args, **kwargs)

    def unexpected(*args, **kwargs):
        pytest.fail("unreadable cache must not trigger download")

    monkeypatch.setattr(cli.bridge, "_bridge_cache_path", lambda: binary)
    monkeypatch.setattr(cli.bridge, "_download_bridge", unexpected)
    monkeypatch.setattr(Path, "stat", denied)
    assert cli.main(["bridge", "install"]) == 1
    assert "private-path" not in capsys.readouterr().err
    assert binary.read_bytes() == b"verified by another installation"


def test_missing_key_does_not_reinitialize_an_existing_session(
    cli_workspace: Path,
) -> None:
    path = cli_workspace / ".state" / "session.enc"
    path.parent.mkdir()
    path.write_bytes(b"existing ciphertext")
    with pytest.raises(SessionStorageError, match="thiếu khóa"):
        open_session_storage(create_key=True)
    assert path.read_bytes() == b"existing ciphertext"


@pytest.mark.asyncio
async def test_starter_starts_even_without_a_chat_target(
    cli_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_reply(*args: object, **kwargs: object) -> None:
        pytest.fail("the starter must not send without FB_CHAT_JID")

    class Listener:
        startup_timeout = 1
        on_message = staticmethod(lambda handler: None)
        send_e2ee_message = staticmethod(no_reply)

        async def connect_mqtt(self) -> None:
            return None

        def wait_until_connected(self, timeout: int, *, require_e2ee: bool) -> bool:
            assert require_e2ee is True
            return True

    async def load(*, storage: object) -> dict[str, str]:
        return {"FacebookID": "100"}

    monkeypatch.setattr(_starter, "open_session_storage", lambda: object())
    monkeypatch.setattr(_starter, "dataGetHome", load)
    monkeypatch.setattr(
        _starter, "listeningE2EEEvent", lambda *args, **kwargs: Listener()
    )
    await _starter.main()
    assert "E2EE sẵn sàng" in capsys.readouterr().out
