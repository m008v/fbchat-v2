from unittest.mock import patch

import h11
import httpx
import pytest

from _core._facebookLogin import _build_cookie_export, jsonResults
from _messaging._attachments import (
    _build_request,
    _parse_response,
    _to_send_attachment_type,
    func,
    _upload_blocking,
)
from conftest import HttpxResponseMock


def test_build_request(mock_dataFB, tmp_path):
    dummy_file = tmp_path / "test.jpg"
    dummy_file.write_bytes(b"dummy_content")

    req = _build_request(str(dummy_file), mock_dataFB)

    assert req["url"] == "https://upload.facebook.com/ajax/mercury/upload.php"
    assert req["headers"]["Cookie"] == mock_dataFB["cookieFacebook"]
    assert req["data"]["fb_dtsg"] == mock_dataFB["fb_dtsg"]
    assert "__req" in req["data"]
    assert "jazoest" not in req["data"]
    assert "__user" not in req["data"]
    assert "__rev" not in req["data"]
    assert "av" not in req["data"]
    assert req["data"]["voice_clip"] is False
    assert "upload_0" in req["files"]

    # Just check the file name and mime type in the tuple
    assert req["files"]["upload_0"][0] == "test.jpg"
    assert req["files"]["upload_0"][2] == "image/jpeg"
    req["files"]["upload_0"][1].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
async def test_direct_login_cookie_reaches_upload_as_valid_http11_header(
    mock_dataFB, tmp_path, blocking
):
    file = tmp_path / "sample.jpg"
    file.write_bytes(b"image")
    cookies = _build_cookie_export(
        [{"name": "c_user", "value": "101"}, {"name": "xs", "value": "a=b"}]
    )
    exported = jsonResults({}, 1, cookies)["success"]["setCookies"]
    raw = "\t " + exported
    mock_dataFB["cookieFacebook"] = raw

    def upload(request):
        h11.Request(
            method=request.method,
            target=request.url.raw_path,
            headers=request.headers.raw,
        )
        assert request.headers["cookie"] == "c_user=101; xs=a=b;"
        return httpx.Response(
            200, json={"payload": {"metadata": [{"attachmentID": 1}]}}
        )

    transport = httpx.MockTransport(upload)
    if blocking:
        with httpx.Client(transport=transport) as client:
            result = _upload_blocking(str(file), mock_dataFB, client=client)
    else:
        async with httpx.AsyncClient(transport=transport) as client:
            result = await func(str(file), mock_dataFB, client=client)

    assert result["attachmentID"] == 1
    assert mock_dataFB["cookieFacebook"] == raw


@pytest.mark.parametrize(
    "raw", ["\rmarker", "marker\n ", "marker\r\nX: 1", "mark\x00er"]
)
def test_invalid_upload_cookie_fails_before_opening_file(tmp_path, mock_dataFB, raw):
    file = tmp_path / "sample.jpg"
    file.write_bytes(b"image")
    mock_dataFB["cookieFacebook"] = raw
    with patch("pathlib.Path.open") as opened, pytest.raises(ValueError) as error:
        _build_request(str(file), mock_dataFB)
    opened.assert_not_called()
    assert "mark" not in str(error.value)


def test_parse_response_success():
    resp_text = 'for (;;);{"payload": {"metadata": [{"attachmentID": 12345, "filename": "a", "videoDuration": null, "attachmentUrl": "http://img.com", "attachmentType": "image/jpeg"}]}}'
    result = _parse_response(resp_text)
    assert result is not None
    assert result["attachmentID"] == 12345
    assert result["attachmentType"] == "image/jpeg"
    assert result["typeAttachment"] == "image"


def test_parse_response_supports_legacy_type_attachment_key():
    resp_text = 'for (;;);{"payload": {"metadata": {"0": {"attachmentID": 12345, "attachmentUrl": "http://file.com", "typeAttachment": "application/pdf"}}}}'
    result = _parse_response(resp_text)
    assert result is not None
    assert result["attachmentType"] == "application/pdf"
    assert result["typeAttachment"] == "file"


def test_parse_response_supports_legacy_fbchat_image_id():
    resp_text = 'for (;;);{"payload": {"metadata": [{"image_id": "12345"}]}}'
    result = _parse_response(resp_text)
    assert result is not None
    assert result["attachmentID"] == "12345"
    assert result["typeAttachment"] == "image"


def test_parse_response_supports_legacy_fbchat_gif_id():
    resp_text = 'for (;;);{"payload": {"metadata": [{"gif_id": "67890"}]}}'
    result = _parse_response(resp_text)
    assert result is not None
    assert result["attachmentID"] == "67890"
    assert result["typeAttachment"] == "gif"


def test_parse_response_supports_original_values_order_fallback():
    resp_text = (
        'for (;;);{"payload":{"metadata":{"0":{"id":999,'
        '"name":"sample.png","mime":"image/png","url":"https://example.test/a.png"}}}}'
    )
    result = _parse_response(resp_text)
    assert result is not None
    assert result["attachmentID"] == 999
    assert result["attachmentType"] == "image/png"
    assert result["attachmentUrl"] == "https://example.test/a.png"
    assert result["typeAttachment"] == "image"


def test_parse_response_failure():
    resp_text = 'for (;;);{"error": 1}'
    result = _parse_response(resp_text)
    assert result is None


@pytest.mark.parametrize(
    "resp_text",
    [
        "for (;;);null",
        'for (;;);{"payload": null}',
        'for (;;);{"payload": []}',
        'for (;;);{"payload": {"metadata": null}}',
    ],
)
def test_parse_response_ignores_empty_or_malformed_payload(resp_text):
    assert _parse_response(resp_text) is None


def test_parse_response_can_return_upload_error_details():
    resp_text = (
        'for (;;);{"error":1357001,"errorSummary":"Upload blocked",'
        '"errorDescription":"Session checkpointed","payload":null}'
    )
    result = _parse_response(resp_text, include_error=True)
    assert result is not None
    assert result["error"] == 1
    assert result["payload"]["error-code"] == 1357001
    assert result["payload"]["error-summary"] == "Upload blocked"
    assert result["payload"]["error-description"] == "Session checkpointed"
    assert "raw-excerpt" in result["payload"]


def test_parse_response_can_return_non_json_upload_error_excerpt():
    result = _parse_response("<html>checkpoint</html>", include_error=True)
    assert result is not None
    assert result["error"] == 1
    assert result["payload"]["raw-excerpt"] == "<html>checkpoint</html>"


def test_parse_response_marks_null_metadata_as_file_rejected():
    resp_text = (
        'for (;;);{"__ar":1,"payload":{"uploadID":null,' '"metadata":{"0":null}}}'
    )
    result = _parse_response(resp_text, include_error=True)
    assert result is not None
    assert result["error"] == 1
    assert result["payload"]["upload-id"] is None
    assert result["payload"]["metadata"] == {"0": None}
    assert result["payload"]["file-rejected"] is True


@pytest.mark.parametrize(
    ("mime_type", "send_type"),
    [
        ("image/jpeg", "image"),
        ("image/gif", "gif"),
        ("video/mp4", "video"),
        ("audio/mpeg", "audio"),
        ("application/pdf", "file"),
        (None, "file"),
    ],
)
def test_to_send_attachment_type(mime_type, send_type):
    assert _to_send_attachment_type(mime_type) == send_type


@patch("httpx.Client.post")
def test_attachments_func(mock_post, mock_dataFB, tmp_path):
    dummy_file = tmp_path / "test.jpg"
    dummy_file.write_bytes(b"dummy_content")
    mock_resp = HttpxResponseMock(
        200,
        b'for (;;);{"payload": {"metadata": [{"attachmentID": 123, "filename": "a", "videoDuration": null, "attachmentUrl": "http://url", "attachmentType": "image/jpeg"}]}}',
    )
    mock_post.return_value = mock_resp

    res = _upload_blocking(str(dummy_file), mock_dataFB)
    assert res is not None
    assert res["attachmentID"] == 123
    assert res["typeAttachment"] == "image"
    mock_post.assert_called_once()


@pytest.mark.asyncio
@patch("httpx.AsyncClient.post")
async def test_attachments_func_awaitable(mock_post_async, mock_dataFB, tmp_path):
    dummy_file = tmp_path / "test.jpg"
    dummy_file.write_bytes(b"dummy_content")
    mock_resp = HttpxResponseMock(
        200,
        b'for (;;);{"payload": {"metadata": [{"attachmentID": 123, "filename": "a", "videoDuration": null, "attachmentUrl": "http://url", "attachmentType": "image/jpeg"}]}}',
    )
    mock_post_async.return_value = mock_resp

    res = await func(str(dummy_file), mock_dataFB)
    assert res is not None
    assert res["attachmentID"] == 123
    assert res["typeAttachment"] == "image"
    mock_post_async.assert_awaited_once()
    files = mock_post_async.call_args.kwargs["files"]
    assert files["upload_0"][1].closed
