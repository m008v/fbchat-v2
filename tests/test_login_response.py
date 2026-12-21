"""Offline checks for login response handling at every step."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from _core import _facebookLogin as login

pytestmark = pytest.mark.asyncio

MARKER = "private-response-fixture"
USER = {"name": "c_user", "value": "123"}
XS = {"name": "xs", "value": "a=b"}
SESSION = {"session_cookies": [USER, XS]}
CHALLENGE = {
    "error": {
        "error_subcode": 1348023,
        "error_data": {"uid": "123", "login_first_factor": "fixture"},
    }
}


@pytest.fixture(params=["async", "blocking"])
def run_login(monkeypatch, request):
    monkeypatch.setattr(login, "_DOTENV_LOADED", True)
    monkeypatch.setenv("FBCHAT_API_KEY", "fixture")
    monkeypatch.setenv("FBCHAT_APP_ACCESS_TOKEN", "fixture")

    async def run(*responses, otp="123456", otp_prompt=None):
        blocking = request.param == "blocking"
        post = Mock(side_effect=responses) if blocking else Mock()
        post_async = AsyncMock() if blocking else AsyncMock(side_effect=responses)
        monkeypatch.setattr(login, "post_blocking", post)
        monkeypatch.setattr(login, "post_async", post_async)
        if not blocking and otp_prompt is not None:
            otp = None
        client = login.loginFacebook("user@example.invalid", "fixture", otp)
        result = (
            client.main_blocking()
            if blocking
            else await client.main(otp_prompt=otp_prompt)
        )
        assert post.call_count == (len(responses) if blocking else 0)
        assert post_async.await_count == (0 if blocking else len(responses))
        return result

    return run


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("nested", [True, False])
async def test_api_error_wins_over_session_without_reflecting_secrets(
    run_login, status, nested, capsys, caplog
):
    error = {
        "error_subcode": 456,
        "error_data": {"private": MARKER},
        "fbtrace_id": MARKER,
    }
    if nested:
        error = {
            "error": {
                **error,
                "code": 190,
                "error_user_title": MARKER,
                "error_user_msg": MARKER,
            }
        }
    else:
        error.update(error_code=190, error_title=MARKER, error_msg=MARKER)
    payload = {**SESSION, **error, "access_token": MARKER}
    result = await run_login(httpx.Response(status, json=payload))
    assert set(result) == {"error"}
    assert result["error"]["error_code"] == 190
    assert result["error"]["error_subcode"] == 456
    assert result["error"]["description"]
    captured = capsys.readouterr()
    assert MARKER not in repr(result) + captured.out + captured.err + caplog.text


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(200, json={"error_code": 190, "error_msg": MARKER}), 190),
        (httpx.Response(200, json={"error_msg": MARKER}), -1),
        (httpx.Response(200, json={**SESSION, "error_code": 401}), 401),
        (httpx.Response(200, json={**SESSION, "error": MARKER}), -1),
        (httpx.Response(200, json={"error": {"error_subcode": []}}), -1),
        (httpx.Response(200, json={**SESSION, "errors": [MARKER]}), -1),
        (httpx.Response(200, json={**SESSION, "access_token": [MARKER]}), -1),
        (httpx.Response(200, json={**SESSION, "error_title": MARKER}), -1),
        (httpx.Response(200, json={**SESSION, "error_code": MARKER}), -1),
        (httpx.Response(200, json={}), -1),
        (httpx.Response(200, json=[]), -1),
        (httpx.Response(200, text=MARKER), -1),
        (httpx.Response(302, json=SESSION), 302),
        (httpx.Response(403, json=SESSION), 403),
        (httpx.Response(429, json=CHALLENGE), 429),
        (httpx.Response(502, text=MARKER), 502),
        (httpx.Response(503, json=CHALLENGE), 503),
        (httpx.ReadTimeout(MARKER), -1),
    ],
)
async def test_incomplete_or_failed_response_never_succeeds(run_login, response, code):
    result = await run_login(response)
    assert set(result) == {"error"}
    assert result["error"]["error_code"] == code
    assert MARKER not in repr(result)


@pytest.mark.parametrize(
    "cookies",
    [
        None,
        [],
        "c_user=123; xs=a=b;",
        {"c_user": "123", "xs": "a=b"},
        [USER],
        [XS],
        [USER, XS, None],
        [USER, XS, {}],
        [USER, XS, {"name": "bad=name", "value": MARKER}],
        [USER, XS, {"name": "fr", "value": None}],
        [USER, XS, {"name": "xs", "value": MARKER}],
        [{"name": "c_user", "value": "abc"}, XS],
        [USER, {"name": "xs", "value": "  "}],
        [USER, {"name": "xs", "value": [MARKER]}],
        [USER, {"name": "xs", "value": f"{MARKER}; c_user=999"}],
        [USER, {"name": "xs", "value": f"{MARKER}\r\n"}],
    ],
)
async def test_invalid_cookie_list_rejects_the_entire_session(run_login, cookies):
    payload = {"session_cookies": cookies, "access_token": MARKER}
    result = await run_login(httpx.Response(200, json=payload))
    assert set(result) == {"error"}
    assert result["error"]["error_code"] == -1
    assert MARKER not in repr(result)


@pytest.mark.parametrize("challenge_status", [None, 400, 401])
async def test_minimal_http_session_keeps_legacy_export(run_login, challenge_status):
    responses = []
    if challenge_status:
        responses.append(httpx.Response(challenge_status, json=CHALLENGE))
    responses.append(httpx.Response(200, json=SESSION))
    result = await run_login(*responses, otp_prompt=Mock(return_value="123456"))
    assert result == {
        "success": {
            "setCookies": "c_user=123; xs=a=b; ",
            "accessTokenFB": "",
            "cookiesKey-ValueList": SESSION["session_cookies"],
        }
    }


@pytest.mark.parametrize(
    "metadata",
    [
        {"uid": [MARKER], "login_first_factor": "fixture"},
        {"uid": "123", "login_first_factor": {"private": MARKER}},
        {"uid": "123", "login_first_factor": "  "},
        MARKER,
    ],
)
async def test_malformed_challenge_cannot_trigger_otp_request(run_login, metadata):
    error = {"error_subcode": 1348162, "error_data": metadata}
    result = await run_login(httpx.Response(400, json={"error": error}))
    assert result["error"]["error_code"] == -3
    assert result["error"]["error_subcode"] == 1348162
    assert MARKER not in repr(result)


@pytest.mark.parametrize("status", [200, 400])
async def test_outer_subcode_cannot_trigger_nested_challenge(run_login, status):
    payload = {
        "error_subcode": 1348162,
        "error": {"code": 190, "error_data": CHALLENGE["error"]["error_data"]},
    }
    prompt = Mock(return_value="123456")
    result = await run_login(httpx.Response(status, json=payload), otp_prompt=prompt)
    prompt.assert_not_called()
    assert result["error"]["error_code"] == 190
    assert result["error"]["error_subcode"] is None


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("uid", ["bad-id", -1, 0, "000", True, "\u0661"])
async def test_invalid_challenge_uid_cannot_prompt_or_send_otp(run_login, status, uid):
    error = {
        "error_subcode": 1348162,
        "error_data": {"uid": uid, "login_first_factor": "fixture"},
    }
    prompt = Mock(return_value="123456")
    result = await run_login(
        httpx.Response(status, json={"error": error}), otp_prompt=prompt
    )
    prompt.assert_not_called()
    assert result["error"]["error_code"] == -3
    assert result["error"]["error_subcode"] == 1348162


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(429, json=CHALLENGE),
        httpx.Response(502, text=MARKER),
        httpx.Response(503, json=CHALLENGE),
        httpx.ReadTimeout(MARKER),
    ],
)
async def test_no_two_factor_fallback_after_transport_failure(run_login, failure):
    result = await run_login(httpx.Response(400, json=CHALLENGE), failure)
    assert set(result) == {"error"}
    assert result["error"]["error_code"] == getattr(failure, "status_code", -1)
    assert MARKER not in repr(result)


@pytest.mark.parametrize("step", [2, 3, 4])
@pytest.mark.parametrize(
    "invalid_result", [{"session_cookies": [USER]}, {"error_code": 190}]
)
async def test_every_two_factor_step_validates_the_response(
    run_login, monkeypatch, step, invalid_result
):
    responses = [httpx.Response(200, json=CHALLENGE)]
    responses.extend(
        httpx.Response(400, json={"error": {"code": 401}}) for _ in range(step - 2)
    )
    responses.append(httpx.Response(200, json=invalid_result))
    if step == 4:
        monkeypatch.setattr(
            login, "_get_token_2fa_local", Mock(side_effect=["123456", "654321"])
        )
    result = await run_login(*responses, otp="fixture" if step == 4 else "123456")
    assert set(result) == {"error"}
    assert result["error"]["error_code"] == invalid_result.get("error_code", -1)
