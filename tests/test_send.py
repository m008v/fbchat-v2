import json
from unittest.mock import Mock, patch

import httpx
import pytest

from _messaging._send import api
from conftest import HttpxResponseMock


def test_api_init():
    sender = api()
    assert sender.results == {}
    assert "is_unread" in sender.properties


def test_api_send(mock_dataFB):
    sender = api()
    with patch("httpx.Client.send") as mock_post:
        mock_resp = Mock()
        mock_resp.text = 'for (;;);{"payload": {"actions": [{"message_id": "123456", "timestamp": 123456789}], "success": 1}}'
        mock_post.return_value = mock_resp

        result = sender.send_blocking(mock_dataFB, "Hello", "123456")

        assert "payload" in result
        assert result["payload"]["messageID"] == "123456"
        assert result["payload"]["timestamp"] == 123456789
        mock_post.assert_called_once()
        assert mock_post.call_args.args[0].method == "POST"


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["root", "payload"])
@pytest.mark.parametrize(
    "failure",
    [
        {"error": 42, "errorDescription": "Từ chối gửi"},
        {"errors": [{"message": "denied"}]},
        {"success": False},
    ],
)
async def test_send_explicit_failure_overrides_message_id(mock_dataFB, level, failure):
    body = {"payload": {"actions": [{"message_id": "mid.1"}]}}
    (body if level == "root" else body["payload"]).update(failure)
    response = "for (;;);" + json.dumps(body)
    sync_post = Mock(return_value=httpx.Response(200, text=response))
    async_post = Mock(return_value=httpx.Response(200, text=response))
    args = (mock_dataFB, "Tin nhắn", "123")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(async_post)
    ) as async_client:
        result = await api().send(*args, client=async_client)
    with httpx.Client(transport=httpx.MockTransport(sync_post)) as sync_client:
        assert api().send_blocking(*args, client=sync_client) == result
    assert result["error"] == 1
    assert "success" not in result
    assert result["payload"]["error-description"]
    if "error" in failure:
        assert result["payload"]["error-code"] == 42
        assert result["payload"]["error-description"] == "Từ chối gửi"
    for post in (sync_post, async_post):
        post.assert_called_once()
        assert post.call_args.args[0].method == "POST"


@pytest.mark.parametrize(
    "text",
    [
        "invalid",
        "null",
        "[]",
        '{"payload":[1]}',
        '{"payload":{"actions":{"0":{"message_id":"mid.1"}}}}',
        '{"payload":{"actions":[null]}}',
        '{"payload":{"actions":[{"message_id":" "}]}}',
        '{"payload":{"actions":[{"message_id":true}]}}',
        '{"payload":{"actions":[{"message_id":{"id":"mid.1"}}]}}',
        '{"error":{"code":42},"errorDescription":{"metadata":"PRIVATE_FIXTURE"}}',
    ],
)
def test_send_blocking_rejects_malformed_confirmation(mock_dataFB, text):
    client = Mock(spec=httpx.Client)
    client.send.return_value = HttpxResponseMock(200, text)
    result = api().send_blocking(mock_dataFB, "Tin nhắn", "123", client=client)
    assert result["error"] == 1
    assert "success" not in result
    assert isinstance(result["payload"]["error-description"], str)
    assert "PRIVATE_FIXTURE" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attachment_id", [[], "", " ", [""], [123, " "], [None], 0, -1, True]
)
async def test_send_rejects_invalid_attachment_ids_before_http(
    mock_dataFB, attachment_id
):
    args = (mock_dataFB, "", "123", "image", attachment_id)
    sync_client = Mock(spec=httpx.Client)
    async_client = Mock(spec=httpx.AsyncClient)
    sync_client.post.side_effect = AssertionError("Không được gọi HTTP")
    async_client.post.side_effect = AssertionError("Không được gọi HTTP")
    with pytest.raises(ValueError, match="attachmentID"):
        api().send_blocking(*args, client=sync_client)
    with pytest.raises(ValueError, match="attachmentID"):
        await api().send(*args, client=async_client)
    sync_client.post.assert_not_called()
    async_client.post.assert_not_called()
    sync_client.send.assert_not_called()
    async_client.send.assert_not_called()


@pytest.mark.parametrize(
    "attachment_id, expected", [(12, [12]), (["01", 23], ["01", 23])]
)
def test_send_attachment_only_preserves_ids(mock_dataFB, attachment_id, expected):
    client = Mock(spec=httpx.Client)
    client.send.return_value = HttpxResponseMock(
        200, '{"error":0,"errors":[],"payload":{"actions":[{"message_id":123}]}}'
    )
    result = api().send_blocking(
        mock_dataFB, "", "123", "image", attachment_id, client=client
    )
    assert result["success"] == 1
    assert result["payload"]["messageID"] == 123
    client.send.assert_called_once_with(client.build_request.return_value)
    assert client.build_request.call_args.args[0] == "POST"
    form = client.build_request.call_args.kwargs["data"]
    assert form["has_attachment"] is True
    assert [form[f"image_ids[{i}]"] for i in range(len(expected))] == expected
