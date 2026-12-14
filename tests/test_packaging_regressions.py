from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import importlib
import importlib.util
import re
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

import fbchat_v2
from fbchat_v2 import (
    AccountTransport,
    BotAttachment,
    BotContext,
    BotError,
    BotEvent,
    BotManager,
    BotMessage,
    BotMetrics,
    BotRouter,
    BridgeActions,
    ConnectionFailure,
    E2EESendAPI,
    EncryptedFileSessionStorage,
    EnvSessionStorage,
    EventKind,
    FileSessionStorage,
    MessengerBot,
    MetricUpdate,
    MetricsSnapshot,
    ReconnectPolicy,
    RedisSessionStorage,
    SendAPI,
    SendRateLimit,
    SessionStorageError,
    TransportError,
    changeTheme,
    createNotes,
    dataGetHome,
    editMessage,
    listeningE2EEEvent,
    listeningEvent,
    prometheus_metrics,
    sendingE2EEEvent,
)
from fbchat_v2._features._facebook import _get_user_info, _unFriend
from fbchat_v2._features._thread import _all_thread_data
from fbchat_v2._messaging import _listening_e2ee as e2ee
from fbchat_v2._messaging._listening import listeningEvent as ListeningEventDirect
from fbchat_v2._messaging._router import parse_bridge_event
import httpx
import pytest

PACKAGE_ROOT = Path(fbchat_v2.__file__).resolve().parent
EXPECTED_BRIDGE_ASSETS = frozenset(
    {
        "fbchat-bridge-e2ee-darwin-amd64",
        "fbchat-bridge-e2ee-darwin-arm64",
        "fbchat-bridge-e2ee-linux-amd64",
        "fbchat-bridge-e2ee-linux-arm64",
        "fbchat-bridge-e2ee-windows-amd64.exe",
    }
)
FORBIDDEN_TOP_LEVEL_IMPORTS = frozenset(
    {
        "_core",
        "_features",
        "_messaging",
        "scripts",
        "tests",
        "examples",
        "package_templates",
    }
)


class _ReleaseResponse:
    def __init__(self, payload: dict[str, Any], url: str) -> None:
        self._payload = payload
        self.url = httpx.URL(url)
        self.history: list[Any] = []

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _StreamResponse:
    def __init__(self, content: bytes, url: str) -> None:
        self._content = content
        self.url = httpx.URL(url)
        self.history: list[Any] = []
        self.headers = {"content-length": str(len(content))}

    def __enter__(self) -> "_StreamResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, chunk_size: int) -> list[bytes]:
        return [
            self._content[index : index + chunk_size]
            for index in range(0, len(self._content), chunk_size)
        ]


def test_public_namespace_and_version_are_stable() -> None:
    assert fbchat_v2.__version__ == version("fbchat-v2") == "2.4.1"
    assert callable(_unFriend.func)
    assert callable(_get_user_info.func)
    assert ListeningEventDirect is listeningEvent


def test_all_top_level_exports_resolve_inside_fbchat_v2_namespace() -> None:
    exported = {
        "__version__": fbchat_v2.__version__,
        "__author__": fbchat_v2.__author__,
        "__license__": fbchat_v2.__license__,
        "dataGetHome": dataGetHome,
        "MessengerBot": MessengerBot,
        "BotManager": BotManager,
        "BotRouter": BotRouter,
        "BotContext": BotContext,
        "BotEvent": BotEvent,
        "BotAttachment": BotAttachment,
        "EventKind": EventKind,
        "BotMessage": BotMessage,
        "BotError": BotError,
        "BotMetrics": BotMetrics,
        "MetricUpdate": MetricUpdate,
        "MetricsSnapshot": MetricsSnapshot,
        "prometheus_metrics": prometheus_metrics,
        "EnvSessionStorage": EnvSessionStorage,
        "FileSessionStorage": FileSessionStorage,
        "EncryptedFileSessionStorage": EncryptedFileSessionStorage,
        "RedisSessionStorage": RedisSessionStorage,
        "SessionStorageError": SessionStorageError,
        "AccountTransport": AccountTransport,
        "SendRateLimit": SendRateLimit,
        "TransportError": TransportError,
        "listeningEvent": listeningEvent,
        "listeningE2EEEvent": listeningE2EEEvent,
        "ReconnectPolicy": ReconnectPolicy,
        "ConnectionFailure": ConnectionFailure,
        "BridgeActions": BridgeActions,
        "SendAPI": SendAPI,
        "E2EESendAPI": E2EESendAPI,
        "sendingE2EEEvent": sendingE2EEEvent,
        "editMessage": editMessage,
        "changeTheme": changeTheme,
        "createNotes": createNotes,
    }
    assert set(fbchat_v2.__all__) == set(exported)
    for name, obj in exported.items():
        assert getattr(fbchat_v2, name) is obj
        mod = getattr(obj, "__module__", None)
        if isinstance(mod, str) and not name.startswith("__") and name != "EventKind":
            assert mod.startswith("fbchat_v2."), (name, mod)


def test_all_packaged_modules_have_no_legacy_imports_and_import_cleanly() -> None:
    py_files = sorted(PACKAGE_ROOT.rglob("*.py"))
    assert len(py_files) >= 60

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top not in FORBIDDEN_TOP_LEVEL_IMPORTS, (
                    py_file,
                    node.lineno,
                    node.module,
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in FORBIDDEN_TOP_LEVEL_IMPORTS, (
                        py_file,
                        node.lineno,
                        alias.name,
                    )

        rel = py_file.relative_to(PACKAGE_ROOT.parent).with_suffix("")
        module_name = ".".join(rel.parts)
        if module_name.endswith(".__init__"):
            module_name = module_name.removesuffix(".__init__")

        if (
            module_name == "fbchat_v2.webhook"
            and importlib.util.find_spec("aiohttp") is None
        ):
            with pytest.raises(ImportError, match="fbchat-v2\\[webhook\\]"):
                importlib.import_module(module_name)
            continue

        imported = importlib.import_module(module_name)
        assert imported.__name__ == module_name


def test_srp_bridge_modules_and_dag_are_intact() -> None:
    ordered = (
        "_bridge_redaction",
        "_bridge_errors",
        "_bridge_binary",
        "_bridge_process",
        "_bridge_watchdog",
        "_listening_e2ee",
    )
    rank = {name: idx for idx, name in enumerate(ordered)}
    messaging_dir = PACKAGE_ROOT / "_messaging"
    for name in ordered:
        path = messaging_dir / f"{name}.py"
        assert path.is_file(), path
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                if "_messaging" in parts:
                    idx = parts.index("_messaging")
                    dep = parts[idx + 1] if idx + 1 < len(parts) else ""
                    if dep in rank:
                        assert rank[dep] < rank[name], (name, dep)

    redaction = importlib.import_module("fbchat_v2._messaging._bridge_redaction")
    errors = importlib.import_module("fbchat_v2._messaging._bridge_errors")
    process = importlib.import_module("fbchat_v2._messaging._bridge_process")
    watchdog = importlib.import_module("fbchat_v2._messaging._bridge_watchdog")

    assert issubclass(watchdog._BridgeProcess, process._BridgeRPCProcess)
    assert e2ee._BridgeProcess is watchdog._BridgeProcess
    assert e2ee.BridgeError is errors.BridgeError
    assert e2ee._redact_bridge_text is redaction._redact_bridge_text


def test_bot_router_and_context_work_end_to_end_via_fbchat_v2() -> None:
    trace: list[str] = []
    sent: list[tuple[int | str, str, str]] = []

    bot = MessengerBot("support", storage=EnvSessionStorage("UNUSED_FOR_TEST"))
    sub = BotRouter()

    @bot.use
    async def outer(ctx: BotContext, call_next: Any) -> None:
        trace.append("mw:in")
        ctx.state["role"] = "admin"
        await call_next()
        trace.append("mw:out")

    @sub.command("ping", aliases=("p",))
    async def on_ping(ctx: BotContext) -> None:
        trace.append(f"cmd:{ctx.command}:{ctx.raw_args}:{ctx.state['role']}")
        await ctx.reply(f"pong {ctx.raw_args}")

    @bot.on_attachment(attachment_type="image")
    async def on_image(ctx: BotContext) -> None:
        trace.append(f"att:{ctx.event.attachments[0].mime_type}")

    @bot.on_reaction(emoji="❤️")
    async def on_react(ctx: BotContext) -> None:
        trace.append(f"react:{ctx.event.emoji}")

    @bot.on_message
    async def legacy_one(msg: BotMessage) -> None:
        trace.append(f"legacy1:{msg.text}")

    @bot.on_message
    async def legacy_two(msg: BotMessage) -> None:
        trace.append(f"legacy2:{msg.text}")

    bot.include_router(sub)

    async def fake_send_text(
        target: int | str,
        text: str,
        *,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, object]:
        sent.append((target, text, reply_to_id))
        return {"messageId": "reply-1"}

    bot.send_text = fake_send_text  # type: ignore[method-assign]

    async def exercise() -> None:
        cmd_event = BotEvent(
            account="support",
            kind="message",
            target=42,
            message_id="mid-secret",
            sender_id="7",
            text="/p xin chào",
        )
        assert "mid-secret" not in repr(cmd_event)
        assert "xin chào" not in repr(cmd_event)
        matched = await bot.router.dispatch(cmd_event, bot)
        assert matched == 1

        att_event = BotEvent(
            account="support",
            kind="message",
            target="peer@msgr",
            message_id="mid-img",
            sender_id="7",
            attachments=(BotAttachment(type="image", mime_type="image/png"),),
            e2ee=True,
        )
        assert await bot.router.dispatch(att_event, bot) == 1

        react_event = BotEvent(
            account="support",
            kind="reaction",
            target=42,
            message_id="mid-secret",
            sender_id="7",
            emoji="❤️",
        )
        assert await bot.router.dispatch(react_event, bot) == 1

    asyncio.run(exercise())

    assert trace == [
        "mw:in",
        "cmd:p:xin chào:admin",
        "mw:out",
        "mw:in",
        "att:image/png",
        "mw:out",
        "mw:in",
        "react:❤️",
        "mw:out",
    ]
    assert sent == [(42, "pong xin chào", "mid-secret")]
    assert len(bot._message_handlers) == 2


@pytest.mark.parametrize(
    ("wire_type", "kind", "receipt_type"),
    [
        ("", "delivery_receipt", "delivered"),
        ("read", "read_receipt", "read"),
        ("played", "played_receipt", "played"),
    ],
)
def test_packaged_e2ee_receipts_limit_and_normalize_ids(
    wire_type: str, kind: str, receipt_type: str
) -> None:
    ids = [" m1 ", "m1", "bad\x7f"] + [""] * 252 + ["m2", "outside"]
    event = parse_bridge_event(
        "support",
        {
            "type": "e2eeReceipt",
            "data": {"type": wire_type, "chat": "peer@msgr", "messageIds": ids},
        },
    )
    assert event is not None
    assert (event.kind, event.receipt_type) == (kind, receipt_type)
    assert event.message_id == "m1"
    assert event.message_ids == ("m1", "m2")


def test_bridge_actions_validate_and_encode_payloads() -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []

    class StubBridge:
        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            recorded.append((method, params))
            return {"ok": True}

        def call_blocking(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            recorded.append((method, params))
            return {"ok": True}

    actions = BridgeActions(StubBridge())  # type: ignore[arg-type]

    async def exercise() -> None:
        await actions.send_reaction(42, "m1", "👍")
        await actions.send_e2ee_reaction("peer@msgr", "m2", "7@msgr", "❤️")
        await actions.send_image(42, b"\x89PNG", filename="pic.png")
        await actions.send_e2ee_document("peer@msgr", b"doc", filename="doc.txt")

    asyncio.run(exercise())
    assert [m for m, _ in recorded] == [
        "sendReaction",
        "sendE2EEReaction",
        "sendImage",
        "sendE2EEDocument",
    ]
    assert recorded[2][1]["data"] == base64.b64encode(b"\x89PNG").decode("ascii")
    with pytest.raises(ValueError, match="filename"):
        asyncio.run(actions.send_file(42, b"x", "../escape.txt"))


def test_cli_entrypoint_and_starter_template(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = importlib.import_module("fbchat_v2.cli")
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == "fbchat 2.4.1"

    target_dir = tmp_path / "sample-bot"
    assert cli.main(["init", str(target_dir)]) == 0
    bot_py = target_dir / "bot.py"
    assert bot_py.is_file()
    compile(bot_py.read_text(encoding="utf-8"), str(bot_py), "exec")


def test_public_reconnect_exports_and_listener_status_are_offline() -> None:
    policy = fbchat_v2.ReconnectPolicy(max_attempts=2, jitter=0.0)
    assert policy.allows(1) is True
    assert policy.allows(3) is False

    failure = fbchat_v2.ConnectionFailure("auth_required")
    assert failure.failure_code == "auth_required"
    assert failure.retryable is False

    listeners = (
        fbchat_v2.listeningEvent({}, reconnect_policy=policy),
        fbchat_v2.listeningE2EEEvent({}, reconnect_policy=policy),
    )
    for listener in listeners:
        assert listener.reconnect_policy is policy
        assert listener.connection_state == "stopped"
        status = listener.connection_status
        assert status == {
            "state": "stopped",
            "reason": "",
            "attempt": 0,
            "next_retry_in": 0.0,
        }
        status["state"] = "connected"
        assert listener.connection_state == "stopped"


def test_explicit_reconnect_policy_requires_structured_bridge_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge = object.__new__(e2ee._BridgeProcess)
    bridge._reconnect_policy = fbchat_v2.ReconnectPolicy()
    hello = {
        "protocolVersion": 1,
        "bridgeVersion": "2.4.1",
        "capabilities": sorted(e2ee._BRIDGE_REQUIRED_CAPABILITIES),
    }
    monkeypatch.setattr(e2ee, "BRIDGE_RELEASE_VERSION", "2.4.1")
    monkeypatch.setattr(bridge, "call_blocking", lambda *args, **kwargs: hello)

    with pytest.raises(e2ee.BridgeError, match="structuredConnectionStatus"):
        bridge._validate_contract()

    hello["capabilities"].append("structuredConnectionStatus")
    assert bridge._validate_contract() == hello


def test_blocking_sequence_refresh_never_calls_async_transport(monkeypatch) -> None:
    listener = listeningEvent({"cookieFacebook": "test"})

    def fail_async(*args, **kwargs):
        raise AssertionError("blocking API called the async transport")

    monkeypatch.setattr(_all_thread_data, "func", fail_async)
    monkeypatch.setattr(
        _all_thread_data,
        "func_blocking",
        lambda data_fb: {"last_seq_id": 42},
    )

    assert listener.get_last_seq_id_blocking() == 42
    assert listener.fbt == {"last_seq_id": 42}


def test_bridge_checksum_state_is_consistent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_digests = {
        "fbchat-bridge-e2ee-darwin-amd64": (
            "05e63c85675a364fef8e88112f21024bdebb2b6c115b94428663445a292f91cc"
        ),
        "fbchat-bridge-e2ee-darwin-arm64": (
            "12778e4c5dcae670b10e92b31222afc199b65cacf896e9287f43473e35892d81"
        ),
        "fbchat-bridge-e2ee-linux-amd64": (
            "7dc9c94c075c3c3ccdc5bad87330a7d24ed3b116a64e75329efb0d466c090705"
        ),
        "fbchat-bridge-e2ee-linux-arm64": (
            "4afb00727a2e47dfcc866d9b38ba8ed21391e4fee7584f1682982552952fdf4e"
        ),
        "fbchat-bridge-e2ee-windows-amd64.exe": (
            "7321eae66d12bc232f99097ccec5e1ab1b9a63c07a9eed4e5bd7c19c6ad4d239"
        ),
    }
    assert e2ee._BRIDGE_RELEASE_REPOSITORY == "m008v/fbchat-v2"
    binary_name = "fbchat-bridge-e2ee-windows-amd64.exe"
    monkeypatch.delenv("FBCHAT_E2EE_SHA256", raising=False)

    assert e2ee.BRIDGE_RELEASE_VERSION == fbchat_v2.__version__ == "2.4.1"
    assert e2ee.BRIDGE_SHA256 == expected_digests
    assert set(e2ee.BRIDGE_SHA256) == EXPECTED_BRIDGE_ASSETS
    for digest in e2ee.BRIDGE_SHA256.values():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert e2ee._release_version_and_digest(binary_name) == (
        "2.4.1",
        expected_digests[binary_name],
    )


def test_namespaced_checkout_resolves_source_and_installed_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module_path = tmp_path / "src" / "fbchat_v2" / "_messaging" / "_listening_e2ee.py"
    module_path.parent.mkdir(parents=True)
    module_path.touch()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "fbchat-v2"\nversion = "2.4.1"\n', encoding="utf-8"
    )

    monkeypatch.setattr(e2ee, "__file__", str(module_path))
    monkeypatch.setattr(e2ee, "_PACKAGE_VERSION", "0.0.0")
    monkeypatch.setattr(e2ee, "BRIDGE_RELEASE_VERSION", None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "cache"))

    assert e2ee._is_source_checkout() is True
    assert e2ee._expected_package_version() == "2.4.1"
    assert e2ee._default_binary_path() == (
        tmp_path / "build" / "fbchat-bridge-e2ee.exe"
    )

    (tmp_path / "pyproject.toml").unlink()
    monkeypatch.setattr(e2ee, "_PACKAGE_VERSION", "2.4.1")
    assert e2ee._is_source_checkout() is False
    assert e2ee._expected_package_version() == "2.4.1"
    assert e2ee._default_binary_path() == (
        tmp_path
        / "cache"
        / "fbchat-v2"
        / "bridge"
        / "v2.4.1"
        / "fbchat-bridge-e2ee.exe"
    )


def test_download_bridge_accepts_canonical_release_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    version_number = "2.4.1"
    binary_name = "fbchat-bridge-e2ee-windows-amd64.exe"
    content = b"verified bridge payload"
    expected_digest = hashlib.sha256(content).hexdigest()
    download_url = (
        "https://github.com/m008v/fbchat-v2/releases/download/"
        f"v{version_number}/{binary_name}"
    )
    api_url = (
        "https://api.github.com/repos/m008v/fbchat-v2/releases/tags/"
        f"v{version_number}"
    )
    payload = {
        "tag_name": f"v{version_number}",
        "assets": [
            {
                "name": binary_name,
                "browser_download_url": download_url,
                "digest": f"sha256:{expected_digest}",
            }
        ],
    }

    monkeypatch.setattr(e2ee, "_PACKAGE_VERSION", version_number)
    monkeypatch.setattr(e2ee, "BRIDGE_RELEASE_VERSION", version_number)
    monkeypatch.setattr(e2ee, "BRIDGE_SHA256", {binary_name: expected_digest})
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr("platform.machine", lambda: "AMD64")
    monkeypatch.delenv("FBCHAT_E2EE_SHA256", raising=False)

    def get_release(url: str, **kwargs: Any) -> _ReleaseResponse:
        assert url == api_url
        assert kwargs["follow_redirects"] is True
        return _ReleaseResponse(payload, url)

    monkeypatch.setattr(e2ee.httpx, "get", get_release)
    monkeypatch.setattr(
        e2ee.httpx,
        "stream",
        lambda *args, **kwargs: _StreamResponse(content, download_url),
    )

    target = tmp_path / "bridge.exe"
    e2ee._download_bridge(target)

    assert target.read_bytes() == content
    assert hashlib.sha256(target.read_bytes()).hexdigest() == expected_digest
    assert not list(tmp_path.glob(".bridge.exe.*.download"))


def test_distributed_webhook_and_retry_policy_work_via_fbchat_v2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import time
    from unittest.mock import AsyncMock

    from aiohttp.test_utils import TestClient, TestServer
    from fakeredis import FakeServer
    from fakeredis.aioredis import FakeRedis

    from fbchat_v2.webhook import (
        DELIVERY_HEADER,
        SIGNATURE_HEADER,
        TIMESTAMP_HEADER,
        WebhookAdapter,
        WebhookRetryPolicy,
        create_health_app,
        sign_webhook,
    )

    secret = b"p" * 32
    alpha = MessengerBot("alpha", storage=EnvSessionStorage("UNUSED_PYPI_A"))
    alpha._listener = object()
    alpha.metrics._connection_changed("connected")
    sent_alpha = AsyncMock(return_value={"messageId": "pypi-mid"})
    monkeypatch.setattr(alpha, "reply", sent_alpha)

    beta = MessengerBot("beta", storage=EnvSessionStorage("UNUSED_PYPI_B"))
    beta._listener = object()
    beta.metrics._connection_changed("connected")

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("fbchat_v2.webhook.asyncio.sleep", fake_sleep)

    async def exercise() -> None:
        fake_server = FakeServer()
        async with (
            FakeRedis(server=fake_server) as redis_a,
            FakeRedis(server=fake_server) as redis_b,
        ):
            manager_a = BotManager([alpha], redis=redis_a, namespace="pypi")
            manager_b = BotManager([beta], redis=redis_b, namespace="pypi")
            adapter_a = WebhookAdapter(
                manager_a,
                endpoint="https://webhook.example.invalid/receive",
                secret=secret,
                retry_policy=WebhookRetryPolicy(
                    max_attempts=2, base_delay=0.05, jitter=0.0
                ),
            )
            adapter_b = WebhookAdapter(
                manager_b,
                endpoint="https://webhook.example.invalid/receive",
                secret=secret,
            )
            app_a = create_health_app(manager_a)
            app_b = create_health_app(manager_b)
            adapter_a.attach(app_a)
            adapter_b.attach(app_b)

            attempts: list[httpx.Request] = []

            def transport(request: httpx.Request) -> httpx.Response:
                attempts.append(request)
                if len(attempts) == 1:
                    return httpx.Response(503, headers={"Retry-After": "1"})
                return httpx.Response(204)

            async with (
                TestClient(TestServer(app_a)) as client_a,
                TestClient(TestServer(app_b)) as client_b,
            ):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(transport)
                ) as mock_client:
                    monkeypatch.setattr(adapter_a, "_client", mock_client)
                    await adapter_a._forward(
                        BotMessage("alpha", 99, "mid-pypi-1", "Xin chào PyPI")
                    )

                assert len(attempts) == 2
                assert (
                    attempts[0].headers[DELIVERY_HEADER]
                    == attempts[1].headers[DELIVERY_HEADER]
                )
                token = json.loads(attempts[1].content)["reply_token"]
                body = json.dumps(
                    {"reply_token": token, "text": "Relay từ Worker B"}
                ).encode()
                ts = int(time.time())
                headers = {
                    "Content-Type": "application/json",
                    TIMESTAMP_HEADER: str(ts),
                    SIGNATURE_HEADER: sign_webhook(secret, ts, "reply", body),
                }
                resp = await client_b.post("/reply", data=body, headers=headers)
                assert resp.status == 200
                replay = await client_a.post("/reply", data=body, headers=headers)
                assert replay.status == 410
                assert (await client_a.get("/livez")).status == 200
                metrics_text = await (await client_a.get("/metrics")).text()
                assert (
                    'fbchat_webhook_forwarded_total{account="alpha"} 1' in metrics_text
                )
                assert 'fbchat_webhook_retries_total{account="alpha"} 1' in metrics_text

    asyncio.run(exercise())
    sent_alpha.assert_awaited_once()
