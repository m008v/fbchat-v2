from __future__ import annotations

import asyncio
import base64
import socket
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from _core import _traffic
from _core._session import dataGetHome
from _core._traffic import SendRateLimit, TransportError
from _core._transport import AccountTransport
from _messaging import _changeTheme as change_theme
from _messaging import _editMessage as edit_message
from _messaging import _listening_e2ee as e2ee
from _messaging import _send_e2ee as e2ee_sender
from _messaging._listening import listeningEvent
from _messaging._mqtt_proxy import (
    MQTTProxyConfigError,
    MQTTProxyError,
    open_proxied_socket,
    parse_mqtt_proxy,
)
from _messaging._reconnect import (
    ConnectionFailure,
    ReconnectPolicy,
    classify_connection_error,
)
from _messaging._send import api as SendAPI

COOKIE_A = "c_user=101; xs=fixture-a; datr=fixture-datr; fr=fixture-fr;"
COOKIE_B = "c_user=202; xs=fixture-b; datr=fixture-datr; fr=fixture-fr;"


def _home_response(actor: str = "101", token: str = "fixture-token") -> httpx.Response:
    return httpx.Response(
        200,
        text=(
            f'DTSGInitialData",[],{{"token":"{token}"}} jazoest=22421"'
            f' sessionId":"fixture" "actorID":"{actor}" client_revision":123456,'
        ),
    )


def _mock_http_home(monkeypatch: pytest.MonkeyPatch) -> None:
    original = httpx.AsyncClient

    def factory(**options: Any) -> httpx.AsyncClient:
        options.pop("proxy", None)

        def handle(request: httpx.Request) -> httpx.Response:
            cookie = request.headers.get("cookie", "")
            actor = "101" if "c_user=101" in cookie else "202"
            if request.url.path == "/":
                return _home_response(actor=actor)
            return httpx.Response(
                200, json={"payload": {"actions": [{"message_id": "mid-1"}]}}
            )

        return original(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _start_tcp_server(
    handler: Any,
) -> tuple[socket.socket, int, threading.Thread]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.settimeout(5.0)
    port = server.getsockname()[1]

    def serve() -> None:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(5.0)
            handler(conn)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return server, port, thread


def _recv_exact(conn: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = conn.recv(size - len(buf))
        assert chunk, "unexpected EOF in loopback test server"
        buf.extend(chunk)
    return bytes(buf)


def test_parse_mqtt_proxy_validates_schemes_defaults_and_rejects_https() -> None:
    http_spec = parse_mqtt_proxy("127.0.0.1:8080")
    assert http_spec is not None
    assert (http_spec.scheme, http_spec.host, http_spec.port) == (
        "http",
        "127.0.0.1",
        8080,
    )
    assert http_spec.redacted_url == "http://127.0.0.1:8080"

    socks_spec = parse_mqtt_proxy("socks5://alice:s3cr%40t@127.0.0.1")
    assert socks_spec is not None
    assert (socks_spec.scheme, socks_spec.host, socks_spec.port) == (
        "socks5",
        "127.0.0.1",
        1080,
    )
    assert socks_spec.username == "alice"
    assert socks_spec.password == "s3cr@t"
    assert "s3cr" not in socks_spec.redacted_url

    with pytest.raises(MQTTProxyConfigError, match="http:// và socks5://"):
        parse_mqtt_proxy("https://proxy.example.test:8443")

    with pytest.raises(MQTTProxyConfigError, match="255"):
        parse_mqtt_proxy(f"socks5://{'a' * 256}:pass@127.0.0.1:1080")

    with pytest.raises(MQTTProxyConfigError, match="điều khiển"):
        parse_mqtt_proxy("http://user%0d%0aInjected:pass@127.0.0.1:8080")


def test_open_proxied_socket_http_connect_auth_and_preserves_trailing_stream() -> None:
    seen: list[bytes] = []

    def handle(conn: socket.socket) -> None:
        raw = bytearray()
        while not raw.endswith(b"\r\n\r\n"):
            raw.extend(conn.recv(1))
        seen.append(bytes(raw))
        # Gửi liền payload ngay sau header để xác nhận tunnel không đọc lố byte.
        conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\nTLS-HELLO")

    server, port, thread = _start_tcp_server(handle)
    try:
        spec = parse_mqtt_proxy(f"http://user1:pw2@127.0.0.1:{port}")
        assert spec is not None
        sock = open_proxied_socket("edge-chat.facebook.com", 443, spec, timeout=3.0)
        try:
            assert sock.recv(9) == b"TLS-HELLO"
        finally:
            sock.close()
    finally:
        thread.join(timeout=3.0)
        server.close()

    request_text = seen[0].decode("ascii")
    expected_auth = base64.b64encode(b"user1:pw2").decode("ascii")
    assert request_text.startswith("CONNECT edge-chat.facebook.com:443 HTTP/1.1\r\n")
    assert f"Proxy-Authorization: Basic {expected_auth}\r\n" in request_text


@pytest.mark.parametrize(
    ("status_line", "expected_reason"),
    [
        (b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n", "configuration"),
        (b"HTTP/1.1 502 Bad Gateway\r\n\r\n", "network"),
    ],
)
def test_open_proxied_socket_http_error_classification(
    status_line: bytes, expected_reason: str
) -> None:
    def handle(conn: socket.socket) -> None:
        raw = bytearray()
        while not raw.endswith(b"\r\n\r\n"):
            raw.extend(conn.recv(1))
        conn.sendall(status_line)

    server, port, thread = _start_tcp_server(handle)
    try:
        spec = parse_mqtt_proxy(f"http://127.0.0.1:{port}")
        assert spec is not None
        with pytest.raises(MQTTProxyError) as exc_info:
            open_proxied_socket("edge-chat.facebook.com", 443, spec, timeout=3.0)
        assert exc_info.value.reason == expected_reason
        assert classify_connection_error(exc_info.value) == expected_reason
    finally:
        thread.join(timeout=3.0)
        server.close()


def test_open_proxied_socket_socks5_auth_remote_dns_and_trailing_stream() -> None:
    captured: dict[str, Any] = {}

    def handle(conn: socket.socket) -> None:
        ver, nmethods = _recv_exact(conn, 2)
        methods = _recv_exact(conn, nmethods)
        assert ver == 5 and 2 in methods
        conn.sendall(b"\x05\x02")

        auth_ver = _recv_exact(conn, 1)[0]
        ulen = _recv_exact(conn, 1)[0]
        uname = _recv_exact(conn, ulen)
        plen = _recv_exact(conn, 1)[0]
        passwd = _recv_exact(conn, plen)
        captured["auth"] = (auth_ver, uname, passwd)
        conn.sendall(b"\x01\x00")

        ver, cmd, _rsv, atyp = _recv_exact(conn, 4)
        assert (ver, cmd, atyp) == (5, 1, 3)
        dlen = _recv_exact(conn, 1)[0]
        host = _recv_exact(conn, dlen)
        dport = int.from_bytes(_recv_exact(conn, 2), "big")
        captured["target"] = (host, dport)
        # BND.ADDR IPv4 + nối liền payload để xác nhận không đọc lố.
        conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00SOCKS-OK")

    server, port, thread = _start_tcp_server(handle)
    try:
        spec = parse_mqtt_proxy(f"socks5://dev:pass123@127.0.0.1:{port}")
        assert spec is not None
        sock = open_proxied_socket("edge-chat.facebook.com", 443, spec, timeout=3.0)
        try:
            assert sock.recv(8) == b"SOCKS-OK"
        finally:
            sock.close()
    finally:
        thread.join(timeout=3.0)
        server.close()

    assert captured["auth"] == (1, b"dev", b"pass123")
    assert captured["target"] == (b"edge-chat.facebook.com", 443)


def test_open_proxied_socket_socks5_auth_failure_is_configuration_error() -> None:
    def handle(conn: socket.socket) -> None:
        _ver, nmethods = _recv_exact(conn, 2)
        _recv_exact(conn, nmethods)
        conn.sendall(b"\x05\x02")
        _recv_exact(conn, 1)
        ulen = _recv_exact(conn, 1)[0]
        _recv_exact(conn, ulen)
        plen = _recv_exact(conn, 1)[0]
        _recv_exact(conn, plen)
        conn.sendall(b"\x01\x01")

    server, port, thread = _start_tcp_server(handle)
    try:
        spec = parse_mqtt_proxy(f"socks5://dev:wrong@127.0.0.1:{port}")
        assert spec is not None
        with pytest.raises(MQTTProxyError) as exc_info:
            open_proxied_socket("edge-chat.facebook.com", 443, spec, timeout=3.0)
        assert exc_info.value.reason == "configuration"
        assert "wrong" not in str(exc_info.value)
        assert classify_connection_error(exc_info.value) == "configuration"
    finally:
        thread.join(timeout=3.0)
        server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["http", "socks5"])
async def test_mqtt_listener_and_ls_publish_route_through_account_proxy(
    monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    _mock_http_home(monkeypatch)
    targets: list[tuple[bytes, bytes]] = []

    async def reject_tunnel(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            if scheme == "http":
                request = await reader.readuntil(b"\r\n\r\n")
                method, address, _ = request.split(b"\r\n", 1)[0].split()
                targets.append((method, address))
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            else:
                version, methods = await reader.readexactly(2)
                assert version == 5 and 0 in await reader.readexactly(methods)
                writer.write(b"\x05\x00")
                await writer.drain()
                version, command, _, atyp, size = await reader.readexactly(5)
                assert (version, command, atyp) == (5, 1, 3)
                host = await reader.readexactly(size)
                port = int.from_bytes(await reader.readexactly(2), "big")
                targets.append((b"CONNECT", host + f":{port}".encode()))
                writer.write(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(reject_tunnel, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server, AccountTransport(proxy=f"{scheme}://127.0.0.1:{port}"):
        session = await dataGetHome(COOKIE_A)
        assert session is not None

        # 1. listeningEvent kế thừa proxy từ AccountTransport
        listener = listeningEvent(
            session, reconnect_policy=ReconnectPolicy(enabled=False)
        )
        with pytest.raises(ConnectionFailure) as failed:
            await asyncio.wait_for(listener.connect_mqtt(), timeout=5)
        assert failed.value.reason == "retry_disabled"

        # 2. editMessage đi qua cùng proxy của AccountTransport
        edit_res = await asyncio.wait_for(
            edit_message.editMessage(session, "mid.1", "nội dung mới", timeout=5),
            timeout=5,
        )
        assert edit_res["error"] == 1

        # 3. changeTheme đi qua cùng proxy của AccountTransport
        monkeypatch.setattr(
            change_theme,
            "findTheme",
            AsyncMock(
                return_value={"success": 1, "data": {"id": "77", "name": "Love"}}
            ),
        )
        theme_res = await asyncio.wait_for(
            change_theme.changeTheme(session, "900", "Love", timeout=5),
            timeout=5,
        )
        assert theme_res["error"] == 1

    assert targets == [
        (b"CONNECT", b"edge-chat.facebook.com:443"),
        (b"CONNECT", b"edge-chat.facebook.com:443"),
        (b"CONNECT", b"edge-chat.facebook.com:443"),
    ]


@pytest.mark.asyncio
async def test_mqtt_fails_closed_for_https_proxy_and_proxy_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_http_home(monkeypatch)

    with pytest.raises(MQTTProxyConfigError):
        listeningEvent(
            {"FacebookID": "101", "cookieFacebook": COOKIE_A},
            proxy="https://proxy.example.test:8443",
        )

    async with AccountTransport(proxy="https://proxy.example.test:8443"):
        session = await dataGetHome(COOKIE_A)
        assert session is not None
        listener = listeningEvent(
            session, reconnect_policy=ReconnectPolicy(enabled=False)
        )
        with pytest.raises(ConnectionFailure) as listener_fail:
            await listener.connect_mqtt()
        assert listener_fail.value.reason == "configuration"

        with pytest.raises(MQTTProxyConfigError):
            await edit_message.editMessage(session, "mid.1", "hi")

        with pytest.raises(MQTTProxyConfigError):
            await change_theme.changeTheme(session, "900", "Love")

    async with AccountTransport(proxy="socks5://127.0.0.1:1080"):
        session = await dataGetHome(COOKIE_A)
        assert session is not None
        with pytest.raises(ValueError, match="AccountTransport"):
            await edit_message.editMessage(
                session, "mid.1", "hi", proxy="http://127.0.0.1:3128"
            )
        with pytest.raises(ValueError, match="AccountTransport"):
            await change_theme.changeTheme(
                session, "900", "Love", proxy="http://127.0.0.1:3128"
            )


@pytest.mark.asyncio
async def test_ls_publish_enforces_account_rate_limit_cookie_and_auth_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(
        _traffic, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 0)
    )
    _mock_http_home(monkeypatch)

    published_clients: list[Any] = []

    def fake_make_client(data_fb: dict[str, Any], *, proxy: str | None = None) -> Mock:
        client = Mock()
        client.publish.return_value = SimpleNamespace(rc=0)

        def connect(*args: Any, **kwargs: Any) -> int:
            return 0

        def loop_start() -> None:
            client.on_connect(client, None, {}, 0)
            for idx in range(client.publish.call_count):
                client.on_publish(client, None, idx + 1)

        client.connect.side_effect = connect
        client.loop_start.side_effect = loop_start
        published_clients.append((client, proxy))
        return client

    monkeypatch.setattr(edit_message, "_make_mqtt_client", fake_make_client)
    monkeypatch.setattr(
        change_theme,
        "findTheme",
        AsyncMock(return_value={"success": 1, "data": {"id": "77", "name": "Love"}}),
    )

    async with AccountTransport(
        proxy="socks5://127.0.0.1:1080",
        rate_limit=SendRateLimit(per_thread_burst=1, account_burst=5),
    ) as transport:
        session = await dataGetHome(COOKIE_A)
        assert session is not None

        # Sai cookie của tài khoản khác bị từ chối trước khi kết nối MQTT.
        with pytest.raises(ValueError, match="cookie"):
            await edit_message.editMessage(
                {"FacebookID": "202", "cookieFacebook": COOKIE_B}, "mid.1", "text"
            )

        # Lần đổi theme đầu tiên vào thread 900 thành công và nhận proxy từ transport.
        ok = await change_theme.changeTheme(session, "900", "Love")
        assert ok["success"] == 1
        assert published_clients[-1][1] == "socks5://127.0.0.1:1080"

        # Lần thứ hai ngay lập tức trên cùng thread 900 chạm SendRateLimit per-thread!
        with pytest.raises(TransportError) as limited:
            await change_theme.changeTheme(session, "900", "Love")
        assert limited.value.reason == "local_rate_limited"

        # Nếu listener MQTT báo auth_required (rc=5), toàn bộ transport bị khóa ngay.
        listener = listeningEvent(
            session, reconnect_policy=ReconnectPolicy(enabled=False)
        )
        fake_mqtt = Mock()
        listener.mqtt = fake_mqtt
        listener._on_connect(fake_mqtt, None, {}, 5)

        with pytest.raises(TransportError) as blocked_edit:
            await edit_message.editMessage(session, "mid.2", "text")
        assert blocked_edit.value.reason == "auth_required"

        with pytest.raises(TransportError) as blocked_http:
            await SendAPI().send(session, "hello", 901)
        assert blocked_http.value.reason == "auth_required"

    # Sau khi thoát AccountTransport, _admit_mqtt_publish phải fail-closed.
    with pytest.raises(TransportError) as closed_err:
        transport._admit_mqtt_publish(session, target="900")
    assert closed_err.value.reason == "account_closed"


@pytest.mark.asyncio
async def test_e2ee_sender_standalone_inherits_proxy_checks_capability_and_supports_async(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_http_home(monkeypatch)
    created: list[Any] = []

    class FakeBridge(e2ee._BridgeProcess):
        capabilities = [
            *e2ee._BRIDGE_REQUIRED_CAPABILITIES,
            "structuredConnectionStatus",
            "accountProxy",
        ]

        def _spawn(self) -> int:
            self.closed = False
            self.calls: list[tuple[str, dict[str, Any] | None]] = []
            self._account_transport = None
            created.append(self)
            return 1

        def call_blocking(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            timeout: float = 60.0,
        ) -> dict[str, Any]:
            self.calls.append((method, params))
            if method == "hello":
                return {
                    "protocolVersion": 1,
                    "bridgeVersion": e2ee.BRIDGE_RELEASE_VERSION
                    or e2ee._expected_package_version(),
                    "capabilities": list(self.capabilities),
                }
            if method == "connect":
                return {"user": {"id": "101"}}
            if method == "isConnected":
                return {
                    "connected": True,
                    "e2eeConnected": ("connectE2EE", None) in self.calls,
                }
            if method == "sendE2EEMessage":
                return {"messageId": "mid-e2ee-1", "timestampMs": 1_700_000_000_001}
            return {}

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(e2ee_sender, "_BridgeProcess", FakeBridge)

    # Từ chối truyền proxy kèm listener (reuse mode).
    with pytest.raises(ValueError, match="reuse listener"):
        e2ee_sender.api(
            listener=SimpleNamespace(_bridge=None),  # type: ignore[arg-type]
            proxy="socks5://127.0.0.1:1080",
        )

    async with AccountTransport(proxy="socks5://127.0.0.1:1080") as transport:
        session = await dataGetHome(COOKIE_A)
        assert session is not None

        # Xung đột proxy với AccountTransport bị từ chối fail-fast trước khi spawn.
        mismatch = e2ee_sender.api(
            dataFB=session, binary_path="fake-bridge", proxy="http://127.0.0.1:3128"
        )
        with pytest.raises(ValueError, match="AccountTransport"):
            await mismatch.aconnect()
        assert created == []

        # Standalone async context manager tự kế thừa proxy từ AccountTransport.
        async with e2ee_sender.api(dataFB=session, binary_path="fake-bridge") as sender:
            res1 = await sender.asend("100012345", "xin chào")
            res2 = await sender.asend_to_user("100067890", "chào bạn")
            res3 = await sender.areply(
                {
                    "chatJid": "100012345@msgr",
                    "id": "m0",
                    "senderJid": "100012345@msgr",
                },
                "phản hồi",
            )

        assert res1["success"] == 1
        assert res2["success"] == 1
        assert res3["success"] == 1
        assert len(created) == 1
        bridge = created[0]
        assert bridge.closed is True
        assert bridge._account_transport is transport
        call_methods = [m for m, _ in bridge.calls]
        assert call_methods[:6] == [
            "hello",
            "newClient",
            "connect",
            "isConnected",
            "connectE2EE",
            "isConnected",
        ]
        new_client_cfg = bridge.calls[1][1]
        assert new_client_cfg is not None
        assert new_client_cfg["proxy"] == "socks5://127.0.0.1:1080"

        # Nếu bridge cũ không có capability accountProxy -> fail-closed & đóng bridge.
        FakeBridge.capabilities.remove("accountProxy")
        legacy_sender = e2ee_sender.api(dataFB=session, binary_path="fake-bridge")
        with pytest.raises(e2ee.BridgeError, match="accountProxy|proxy"):
            await legacy_sender.aconnect()
        assert len(created) == 2
        assert created[1].closed is True
        assert created[1].calls == [("hello", None)]
        assert legacy_sender._bridge is None
        assert legacy_sender._connected is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    ["unknown", "bridge_error", "rate_limited", "not_connected", "invalid_chat_jid"],
)
async def test_concurrent_e2ee_sends_isolate_payloads_and_results(outcome: str) -> None:
    invalid = outcome == "invalid_chat_jid"
    before_rpc = threading.Barrier(2, timeout=5)
    after_result = threading.Barrier(2, timeout=5)

    class InterleavedSender(e2ee_sender.api):
        @property
        def bridge(self) -> e2ee._BridgeProcess:
            # JID sai bị loại trước khi gọi bridge nên chỉ đợi nếu có đủ hai RPC.
            if not invalid:
                before_rpc.wait()
            return super().bridge

        def __setattr__(self, name: str, value: object) -> None:
            super().__setattr__(name, value)
            if name == "results" and value:
                # Ép hai lệnh cùng ghi kết quả debug trước khi trả về.
                after_result.wait()

    def rpc(
        method: str, params: dict[str, object], timeout: float
    ) -> dict[str, object]:
        if timeout == 11:
            return {"messageId": "mid-a", "timestampMs": 1}
        if outcome == "bridge_error":
            raise e2ee.BridgeError("mock failure")
        if outcome == "rate_limited":
            raise TransportError("rate_limited", retry_after=3)
        if outcome == "not_connected":
            raise RuntimeError("mock disconnect")
        return {"messageId": "mid-b", "timestampMs": 2, "deliveryStatus": "unknown"}

    listener = Mock(spec=e2ee.listeningE2EEEvent)
    listener._bridge = Mock(spec=e2ee._BridgeProcess)
    listener._bridge.call_blocking.side_effect = rpc
    sender = InterleavedSender(listener=listener)
    first, second = await asyncio.gather(
        sender.asend("101", "alpha", "reply-a", "111", timeout=11),
        sender.asend("bad" if invalid else "202", "beta", "reply-b", "222", timeout=22),
    )

    calls = listener._bridge.call_blocking.call_args_list
    assert len(calls) == (1 if invalid else 2)
    assert all(call.args[0] == "sendE2EEMessage" for call in calls)
    requests = {call.kwargs["timeout"]: call.args[1] for call in calls}
    assert requests[11] == {
        "chatJid": "101@msgr",
        "text": "alpha",
        "replyToId": "reply-a",
        "replyToSenderJid": "111@msgr",
    }
    if not invalid:
        assert requests[22] == {
            "chatJid": "202@msgr",
            "text": "beta",
            "replyToId": "reply-b",
            "replyToSenderJid": "222@msgr",
        }
    assert first == {"success": 1, "payload": {"messageID": "mid-a", "timestamp": 1}}
    if outcome == "unknown":
        assert second == {
            "uncertain": 1,
            "payload": {
                "messageID": "mid-b",
                "timestamp": 2,
                "deliveryStatus": "unknown",
                "retryable": False,
            },
        }
    else:
        assert second["error"] == 1
        assert second["payload"]["error-code"] == outcome
        if outcome == "rate_limited":
            assert second["payload"]["retry_after"] == 3
    assert sender.results in (first, second)


@pytest.mark.asyncio
async def test_listening_e2ee_inherits_account_transport_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_http_home(monkeypatch)
    seen_cfgs: list[dict[str, Any]] = []

    class FakeBridge:
        def __init__(self, binary: Path, **kwargs: Any) -> None:
            self._account_transport = None
            self._metrics = None
            self._send_permitted = None
            self.closed = False

        def connect_client(self, cfg: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            seen_cfgs.append(dict(cfg))
            raise e2ee.BridgeError("stop after capture")

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(e2ee, "_BridgeProcess", FakeBridge)

    async with AccountTransport(proxy="socks5://127.0.0.1:1080"):
        session = await dataGetHome(COOKIE_A)
        assert session is not None
        listener = e2ee.listeningE2EEEvent(
            session,
            binary_path="fake-bridge",
            reconnect_policy=ReconnectPolicy(enabled=False),
        )
        with pytest.raises(e2ee.BridgeError, match="stop after capture"):
            await listener.connect_mqtt()

    assert len(seen_cfgs) == 1
    assert seen_cfgs[0]["proxy"] == "socks5://127.0.0.1:1080"
