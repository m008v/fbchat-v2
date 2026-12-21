import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from _core._session import dataGetHome
from _core._traffic import TransportError
from _core._transport import AccountTransport
from _core._utils import parse_cookie_string
from _messaging import _changeTheme, _editMessage
from _messaging._send import api as SendAPI


@pytest.fixture
def http_paths(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    paths: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/":
            actor = parse_cookie_string(request.headers["cookie"])["c_user"]
            return httpx.Response(
                200,
                text=(
                    'DTSGInitialData",[],{"token":"fixture"} jazoest=22421"'
                    f' sessionId":"fixture" "actorID":"{actor}" client_revision":123456,'
                ),
            )
        if request.url.path == "/api/graphql/":
            theme = {"id": "77", "accessibility_label": "Love"}
            return httpx.Response(
                200, json={"data": {"messenger_thread_themes": [theme]}}
            )
        assert request.url.path == "/messaging/send/"
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid.1"}]}}
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    return paths


def _reject_first_connection(monkeypatch: pytest.MonkeyPatch, rc: int) -> list[Mock]:
    clients: list[Mock] = []

    def make_client(data_fb, *, proxy):
        code = rc if not clients else 0
        client = Mock()
        client.publish.return_value = SimpleNamespace(rc=0)
        clients.append(client)

        def callbacks():
            client.on_connect(client, None, {}, code)
            for mid in range(1, client.publish.call_count + 1):
                client.on_publish(client, None, mid)

        def loop_start():
            # Luồng mạng Paho không có ContextVar của lời gọi asyncio.to_thread.
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(Context().run, callbacks).result(timeout=2)

        client.loop_start.side_effect = loop_start
        return client

    monkeypatch.setattr(_editMessage, "_make_mqtt_client", make_client)
    return clients


@pytest.mark.asyncio
async def test_ls_auth_refusal_without_transport_keeps_mqtt_error(
    monkeypatch, mock_dataFB
):
    clients = _reject_first_connection(monkeypatch, 5)
    result = await _editMessage.editMessage(mock_dataFB, "mid.1", "text", timeout=2)
    assert result["error"] == 1
    assert result["payload"]["errors"] == ["MQTT connect failed: 5"]
    clients[0].publish.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "publish", [_editMessage.editMessage, _changeTheme.changeTheme]
)
@pytest.mark.parametrize("rc", [4, 5])
async def test_ls_auth_refusal_blocks_only_origin_account(
    monkeypatch, http_paths, publish, rc
):
    clients = _reject_first_connection(monkeypatch, rc)
    async with AccountTransport():
        other = await dataGetHome("c_user=202; xs=fixture-b;")
        async with AccountTransport():
            session = await dataGetHome("c_user=101; xs=fixture-a;")
            result = await publish(session, "900", "Love", timeout=2)
            assert result["error"] == 1
            assert result["payload"]["errors"] == [f"MQTT connect failed: {rc}"]
            clients[0].publish.assert_not_called()
            http_paths.clear()

            blocked = await asyncio.gather(
                SendAPI().send(session, "hello", 901),
                _editMessage.editMessage(session, "mid.1", "text", timeout=2),
                _changeTheme.changeTheme(session, "900", "Love", timeout=2),
                return_exceptions=True,
            )
            assert (http_paths, len(clients)) == ([], 1)
            for error in blocked:
                assert isinstance(error, TransportError)
                assert error.reason == "auth_required"

        assert (await SendAPI().send(other, "hello", 901))["success"] == 1
        assert (await _editMessage.editMessage(other, "mid.2", "text"))["success"] == 1
        assert http_paths == ["/messaging/send/"]
        clients[1].publish.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "publish", [_editMessage.editMessage, _changeTheme.changeTheme]
)
async def test_ls_server_unavailable_allows_retry(monkeypatch, http_paths, publish):
    clients = _reject_first_connection(monkeypatch, 3)
    async with AccountTransport():
        session = await dataGetHome("c_user=101; xs=fixture-a;")
        result = await publish(session, "900", "Love", timeout=2)
        assert result["payload"]["errors"] == ["MQTT connect failed: 3"]
        clients[0].publish.assert_not_called()
        assert (await publish(session, "900", "Love", timeout=2))["success"] == 1
        clients[1].publish.assert_called()
