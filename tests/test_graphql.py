"""Shared GraphQL contract for themes and Messenger Notes. No live requests."""

import asyncio
import json
import ssl
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from _core import _graphql, _utils
from _messaging import _changeTheme as themes
from _messaging import _createNotes as notes


def test_request_error():
    result = _graphql._request_error("Timeout", "fail", "Friendly", 123)
    assert result["errors"] == [
        {
            "message": "Timeout",
            "friendly_name": "Friendly",
            "doc_id": "123",
            "exception": "fail",
        }
    ]


@pytest.mark.parametrize("message", ["Invalid query", "Invalid note"])
def test_graphql_error_response(message):
    error = {"message": message}
    response = {"errors": [error], "data": {"partial": True}}
    assert _graphql.graphql_error(response) == {
        "error": 1,
        "messages": message,
        "details": error,
    }


def test_facebook_error_preserves_message_and_code_without_partial_data():
    response = {"error": 12, "errorDescription": "Rejected", "data": {"id": 9}}
    assert _graphql.graphql_error(response) == {
        "error": 1,
        "messages": "Rejected",
        "details": {"code": 12},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        {"errors": [{"message": "Rejected", "fb_dtsg": "private-marker"}]},
        {
            "error": {
                "message": "Rejected",
                "extra": [{"access_token": "private-marker"}],
            }
        },
        {"data": {"viewer": {"cookieFacebook": "private-marker"}}},
    ],
)
async def test_graphql_failure_hides_echoed_session_fields(
    monkeypatch, mock_dataFB, reply
):
    _intercept(monkeypatch, False, _reply(text=json.dumps(reply)))
    result = await notes.deleteNote(mock_dataFB, "old")
    assert result["error"] == 1
    assert "private-marker" not in repr(result)


def _reply(status=200, text="", **headers):
    return httpx.Response(
        status,
        text=text,
        headers=headers,
        request=httpx.Request("POST", "https://example.test/graphql"),
    )


async def _list_themes(data_fb, blocking, **kwargs):
    if blocking:
        return themes._listThemes_blocking(data_fb, **kwargs)
    return await themes.listThemes(data_fb, **kwargs)


def _intercept(monkeypatch, blocking, *replies):
    mock = Mock if blocking else AsyncMock
    post = mock(side_effect=replies)
    sleep = mock()
    monkeypatch.setattr(_utils, "post_blocking" if blocking else "post_async", post)
    monkeypatch.setattr(_graphql.time if blocking else _graphql.asyncio, "sleep", sleep)
    return post, sleep


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
async def test_query_retries_transient_failures_with_bounded_backoff(
    monkeypatch, mock_dataFB, blocking
):
    post, sleep = _intercept(
        monkeypatch,
        blocking,
        httpx.ReadTimeout("temporary"),
        _reply(502),
        _reply(text='  for (;;); {"data":{"messenger_thread_themes":[]}}'),
    )
    result = await _list_themes(mock_dataFB, blocking, proxy="127.0.0.1:8080")
    assert result["success"] == 1
    assert post.call_count == 3
    assert sleep.call_args_list == [call(0.25), call(0.5)]
    for sent in post.call_args_list:
        request = sent.args[0]
        assert request["timeout"] == 45
        assert request["proxy"] == "http://127.0.0.1:8080"
        assert request["data"]["doc_id"] == str(themes.THEME_LIST_DOC_ID)
        assert json.loads(request["data"]["variables"]) == {"version": "default"}


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        _reply(403),
        _reply(429),
        _reply(503, **{"Retry-After": "30"}),
        _reply(text="<html>private-marker</html>"),
        _reply(text='{"errors":[{"message":"Rejected"}]}'),
    ],
)
async def test_query_does_not_replay_rejections_or_invalid_bodies(
    monkeypatch, mock_dataFB, blocking, response
):
    post, sleep = _intercept(monkeypatch, blocking, response)
    result = await _list_themes(mock_dataFB, blocking)
    assert result["error"] == 1
    assert "private-marker" not in repr(result)
    assert post.call_count == 1
    sleep.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("operation", ["query", "create", "delete"])
async def test_note_retry_budget_and_safe_timeout_details(
    monkeypatch, mock_dataFB, blocking, operation
):
    attempts = 3 if operation == "query" else 1
    post, sleep = _intercept(
        monkeypatch, blocking, *[httpx.ReadTimeout("private-marker")] * attempts
    )
    if operation == "query":
        result = (
            notes._checkNote_blocking(mock_dataFB)
            if blocking
            else await notes.checkNote(mock_dataFB)
        )
    elif operation == "create":
        result = (
            notes._createNote_blocking(mock_dataFB, "Đi cà phê")
            if blocking
            else await notes.createNote(mock_dataFB, "Đi cà phê")
        )
    else:
        result = (
            notes._deleteNote_blocking(mock_dataFB, "old")
            if blocking
            else await notes.deleteNote(mock_dataFB, "old")
        )
    assert result["error"] == 1
    assert result["details"]["exception"] == "ReadTimeout"
    assert "private-marker" not in repr(result)
    assert post.call_count == attempts
    assert sleep.call_count == attempts - 1


@pytest.mark.asyncio
async def test_cancellation_during_backoff_stops_query(monkeypatch, mock_dataFB):
    post, sleep = _intercept(monkeypatch, False, httpx.ReadTimeout("temporary"))
    sleep.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await notes.checkNote(mock_dataFB)
    post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
async def test_query_does_not_retry_certificate_errors(
    monkeypatch, mock_dataFB, blocking
):
    error = httpx.ConnectError("private-marker")
    error.__cause__ = OSError()
    error.__cause__.__cause__ = ssl.SSLCertVerificationError()
    post, sleep = _intercept(monkeypatch, blocking, error)
    result = await _list_themes(mock_dataFB, blocking)
    assert result["error"] == 1
    assert "private-marker" not in repr(result)
    assert post.call_count == 1
    sleep.assert_not_called()
