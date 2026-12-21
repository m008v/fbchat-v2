import json
from unittest.mock import AsyncMock, patch

import pytest
import httpx

from _core._facebookLogin import (
    DEFAULT_FB4A_APP_ACCESS_TOKEN,
    _get_token_2fa_local,
    loginFacebook,
)
from _features._facebook import _createPost, _marketplace, _professional
from _features._thread import _addAdmin
from _messaging._listening import listeningEvent
from _messaging._message_requests import _parse_response as parse_message_requests
from _messaging._send import _build_form as build_send_form


@pytest.mark.asyncio
async def test_add_admin_async_uses_async_http_transport(mock_dataFB):
    transport = AsyncMock(return_value={})
    with patch.object(_addAdmin, "post_form_json_async", transport):
        result = await _addAdmin.func(
            mock_dataFB, "thread-1", "user-1", statusChoice=False
        )

    assert result == {
        "status": "success",
        "message": "Gỡ quản trị viên thành công.",
    }
    transport.assert_awaited_once()


@pytest.mark.asyncio
async def test_professional_accepts_boolean_status(mock_dataFB):
    transport = AsyncMock(
        return_value={
            "data": {"profile_plus_onboarding_dialog_transition": {"success": True}}
        }
    )
    with patch.object(_professional, "post_form_json_async", transport):
        result = await _professional.func(mock_dataFB, True)

    assert result["success"] == 1
    assert result["messages"].startswith("Bật")


def test_create_post_rejects_silently_ignored_attachment(mock_dataFB):
    with pytest.raises(NotImplementedError, match="không còn âm thầm bỏ qua"):
        _createPost._build_form(mock_dataFB, "Bài viết", "attachment-1")


def test_marketplace_supports_all_declared_categories_and_escapes_brand(mock_dataFB):
    form = _marketplace._build_create_form(
        mock_dataFB,
        "Điện thoại",
        'Nhãn "xịn"',
        100,
        "vnd",
        "Mô tả",
        ["điện-thoại"],
        "Mobile phones",
        [123],
        {"latitude": 10.75, "longitude": 106.67},
    )
    variables = json.loads(form["variables"])
    common = variables["input"]["data"]["common"]
    attributes = json.loads(common["attribute_data_json"])

    assert common["category_id"] == _marketplace._CATEGORY_IDS["Mobile phones"]
    assert attributes["brand"] == 'Nhãn "xịn"'
    assert common["photo_ids"] == ["123"]


def test_login_uses_default_fb4a_token_without_env(monkeypatch):
    monkeypatch.delenv("FBCHAT_APP_ACCESS_TOKEN", raising=False)
    calls = []

    def fake_post(url, data, headers):
        calls.append(dict(data))
        return httpx.Response(
            200,
            json={
                "access_token": "access",
                "session_cookies": [
                    {"name": "c_user", "value": "123"},
                    {"name": "xs", "value": "abc"},
                ],
            },
        )

    login = loginFacebook("user@example.com", "secret")

    with patch("httpx.Client.post", side_effect=fake_post):
        result = login.main_blocking()

    assert result["success"]["setCookies"] == "c_user=123; xs=abc; "
    assert calls[0]["access_token"] == DEFAULT_FB4A_APP_ACCESS_TOKEN


def test_totp_is_generated_locally_and_direct_otp_is_preserved():
    # Public RFC 6238 test key (160 bits), compatible with PyOTP's key minimum.
    token = _get_token_2fa_local("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")

    assert token.isdigit() and len(token) == 6
    assert _get_token_2fa_local("123456") == "123456"


def test_login_preserves_fb4a_form_and_timeout(monkeypatch):
    monkeypatch.setenv("FBCHAT_APP_ACCESS_TOKEN", "app|token")
    calls = []

    def fake_post(client, url, data, headers):
        calls.append(
            {
                "url": str(url),
                "data": dict(data),
                "headers": dict(headers),
                "timeout": client.timeout.read,
            }
        )
        return httpx.Response(
            200,
            json={
                "access_token": "access",
                "session_cookies": [
                    {"name": "c_user", "value": "123"},
                    {"name": "xs", "value": "abc"},
                ],
            },
        )

    with patch("httpx.Client.post", autospec=True, side_effect=fake_post):
        result = loginFacebook("user@example.com", "secret").main_blocking()

    assert result["success"]["setCookies"] == "c_user=123; xs=abc; "
    assert calls[0]["url"] == "https://b-graph.facebook.com/auth/login"
    assert calls[0]["timeout"] == 20
    assert calls[0]["headers"]["User-Agent"].startswith("Dalvik/2.1.0")
    assert calls[0]["data"]["credentials_type"] == "password"
    assert calls[0]["data"]["password"] == "secret"
    assert calls[0]["data"]["access_token"] == "app|token"


def test_login_two_factor_prefers_legacy_otp_password(monkeypatch):
    monkeypatch.setenv("FBCHAT_APP_ACCESS_TOKEN", "app|token")
    calls = []

    two_factor_error = {
        "error": {
            "error_subcode": 1348162,
            "error_data": {
                "uid": "10001",
                "login_first_factor": "first-factor",
            },
        }
    }
    success = {
        "access_token": "access",
        "session_cookies": [
            {"name": "c_user", "value": "10001"},
            {"name": "xs", "value": "abc"},
        ],
    }

    def fake_post(url, data, headers):
        calls.append(dict(data))
        return httpx.Response(
            200, json=two_factor_error if len(calls) == 1 else success
        )

    with patch("httpx.Client.post", side_effect=fake_post):
        result = loginFacebook("user@example.com", "secret", "123456").main_blocking()

    assert result["success"]["setCookies"] == "c_user=10001; xs=abc; "
    assert calls[1]["credentials_type"] == "two_factor"
    assert calls[1]["password"] == "123456"
    assert calls[1]["twofactor_code"] == "123456"
    assert calls[1]["userid"] == "10001"
    assert calls[1]["first_factor"] == "first-factor"
    assert calls[1]["jazoest"] == "22327"


@pytest.mark.asyncio
async def test_async_login_keeps_invalid_totp_seed_local():
    challenge = httpx.Response(400, json={"error": {"error_subcode": 1348162}})
    with (
        patch("httpx.AsyncClient.post", return_value=challenge) as post,
        patch(
            "httpx.Client.post",
            side_effect=AssertionError("Blocking HTTP in async login"),
        ),
    ):
        login = loginFacebook("fixture@example.test", "fixture", "INVALID@BASE32")
        result = await login.main()

    assert result["error"]["error_code"] == -2
    assert "INVALID@BASE32" not in result["error"]["description"]
    post.assert_awaited_once()
    assert str(post.call_args.args[0]) == "https://b-graph.facebook.com/auth/login"


def test_listener_constructor_performs_no_network_io(mock_dataFB):
    with patch(
        "_messaging._listening._all_thread_data.func",
        side_effect=AssertionError("không được gọi mạng trong __init__"),
    ):
        listener = listeningEvent(mock_dataFB)

    assert listener.lastSeqID is None
    assert listener.fbt == {}


def test_send_form_validates_attachment_and_reuses_offline_id(mock_dataFB):
    with pytest.raises(ValueError, match="typeAttachment"):
        build_send_form(
            mock_dataFB,
            "Nội dung",
            "thread-1",
            "virus",
            "attachment-1",
            None,
            False,
            None,
        )

    form = build_send_form(
        mock_dataFB,
        "Nội dung",
        "thread-1",
        None,
        None,
        None,
        False,
        None,
    )
    assert form["offline_threading_id"] == form["message_id"]


def test_message_requests_accepts_facebook_json_prefix():
    response = (
        'for (;;);{"o0":{"data":{"viewer":{"message_threads":{"nodes":[]}}}}}'
        '\n{"successful_results":1}'
    )

    result = parse_message_requests(response)

    assert result["success"] == 1
    assert result["data"]["total_count"] == 0
