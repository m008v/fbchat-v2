from unittest.mock import Mock, patch

import h11
import httpx
import pytest

from _core._facebookLogin import _build_cookie_export
from _core._session import _dataGetHome_blocking, dataGetHome


def test_dataGetHome_success():
    with patch("_core._session.send_get_request") as mock_get:
        mock_resp = Mock()
        mock_resp.text = (
            'DTSGInitialData",[],{"token":"mock_dtsg"}'
            ' async_get_token":"mock_dtsg_ag"'
            ' jazoest=22421"'
            ' hash":"mock_hash"'
            ' sessionId":"1234567890"'
            ' "actorID":"10001234567890"'
            ' client_revision":123456,'
        )
        mock_get.return_value = mock_resp

        cookie = "c_user=10001234567890; xs=mock_xs; fr=mock_fr; datr=mock_datr;"
        result = _dataGetHome_blocking(cookie)

        assert result == {
            "fb_dtsg": "mock_dtsg",
            "fb_dtsg_ag": "mock_dtsg_ag",
            "jazoest": "22421",
            "hash": "mock_hash",
            "sessionID": "1234567890",
            "FacebookID": "10001234567890",
            "clientRevision": "123456",
            "cookieFacebook": cookie,
        }
        mock_resp.raise_for_status.assert_called_once()


def test_dataGetHome_network_error():
    with patch(
        "_core._session.send_get_request",
        side_effect=httpx.RequestError("Network error", request=Mock()),
    ):
        result = _dataGetHome_blocking("cookie")
        assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
async def test_login_cookie_is_valid_for_http11_and_subsequent_requests(blocking):
    exported = "".join(
        _build_cookie_export(
            [{"name": "c_user", "value": "101"}, {"name": "xs", "value": "a=b"}]
        )
    )
    expected = "c_user=101; xs=a=b;"
    request = httpx.Request("GET", "https://example.test/")
    response = httpx.Response(
        200,
        request=request,
        text=(
            'DTSGInitialData",[],{"token":"old"} jazoest=22421"'
            ' sessionId":"fixture" "actorID":"101" client_revision":123456,'
        ),
    )
    name = "send_get_request" if blocking else "send_get_request_async"
    with patch(f"_core._session.{name}", return_value=response) as get:
        cookie = "\t " + exported
        session = (
            _dataGetHome_blocking(cookie) if blocking else await dataGetHome(cookie)
        )

    headers = get.call_args.args[0]["headers"]
    h11.Request(
        method="GET", target="/", headers=[("host", "example.test"), *headers.items()]
    )
    assert headers["cookie"] == expected
    assert session["cookieFacebook"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("status_error", [False, True])
async def test_home_errors_never_print_headers_or_url(blocking, status_error, capsys):
    marker = "private-session-marker"
    request = httpx.Request("GET", f"https://example.test/?value={marker}")
    if status_error:
        error = httpx.HTTPStatusError(
            marker, request=request, response=httpx.Response(403, request=request)
        )
    else:
        error = httpx.LocalProtocolError(f"Invalid header {marker}", request=request)
    name = "send_get_request" if blocking else "send_get_request_async"
    with patch(f"_core._session.{name}", side_effect=error):
        cookie = f"c_user=101; xs={marker};"
        result = (
            _dataGetHome_blocking(cookie) if blocking else await dataGetHome(cookie)
        )

    assert result is None
    out, err = capsys.readouterr()
    assert marker not in out + err
    assert ("403" if status_error else "LocalProtocolError") in out + err
