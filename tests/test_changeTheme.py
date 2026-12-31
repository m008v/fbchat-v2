import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from _core import _utils
from _messaging import _changeTheme as themes
from _messaging._changeTheme import _normalize_theme


def test_normalize_theme():
    raw_data = {
        "id": "999",
        "accessibility_label": "Dark Mode",
        "app_color_mode": "DARK",
    }
    normalized = _normalize_theme(raw_data)
    assert normalized is not None
    assert normalized["id"] == "999"
    assert normalized["name"] == "Dark Mode"
    assert normalized["appColorMode"] == "DARK"


def test_normalize_theme_empty():
    assert _normalize_theme({}) is None
    assert _normalize_theme({"no_id": 1}) is None


async def _list_themes(monkeypatch, data_fb, reply, blocking):
    response = httpx.Response(
        200,
        request=httpx.Request("POST", "https://example.test/"),
        text="for (;;);" + json.dumps(reply),
    )
    if blocking:
        monkeypatch.setattr(_utils, "post_blocking", Mock(return_value=response))
        return themes._listThemes_blocking(data_fb)
    monkeypatch.setattr(_utils, "post_async", AsyncMock(return_value=response))
    return await themes.listThemes(data_fb)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
@pytest.mark.parametrize(
    "reply",
    [
        None,
        [],
        {"errors": {"message": "Invalid query"}},
        {"errors": ["bad"]},
        {"error": 1, "data": {"messenger_thread_themes": []}},
        {"data": {"messenger_thread_themes": None}},
        {"data": {"messenger_thread_themes": {}}},
        {"data": {"messenger_thread_themes": [42]}},
    ],
)
async def test_list_themes_rejects_invalid_response(
    monkeypatch, mock_dataFB, blocking, reply
):
    result = await _list_themes(monkeypatch, mock_dataFB, reply, blocking)

    assert result["error"] == 1
    assert result["messages"]
    assert "success" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
async def test_list_themes_accepts_empty_list(monkeypatch, mock_dataFB, blocking):
    reply = {"data": {"messenger_thread_themes": []}}
    result = await _list_themes(monkeypatch, mock_dataFB, reply, blocking)

    assert result["success"] == 1
    assert result["data"] == []
    assert result["total_count"] == 0


@pytest.mark.asyncio
async def test_list_themes_ignores_bad_assets_and_skips_missing_ids(
    monkeypatch, mock_dataFB
):
    uri = "https://example.test/theme.png"
    asset = {"image": {"uri": uri}}
    items = [
        {"name": "No ID"},
        {"id": "42", "background_asset": "bad", "icon_asset": asset},
        {"id": "43", "background_asset": asset, "icon_asset": {"image": [1]}},
    ]
    reply = {"data": {"messenger_thread_themes": items}}
    result = await _list_themes(monkeypatch, mock_dataFB, reply, False)

    assert result["success"] == 1
    assert result["total_count"] == 2
    assert [
        (item["id"], item["backgroundImage"], item["iconAsset"])
        for item in result["data"]
    ] == [("42", None, uri), ("43", uri, None)]


def test_find_theme_blocking_uses_blocking_theme_list(monkeypatch):
    list_themes = Mock(
        return_value={
            "success": 1,
            "data": [{"id": "999", "name": "Dark Mode"}],
        }
    )
    monkeypatch.setattr(themes, "_listThemes_blocking", list_themes)

    result = themes._findTheme_blocking({}, "dark mode")

    list_themes.assert_called_once_with({})
    assert result["success"] == 1
    assert result["data"] == {"id": "999", "name": "Dark Mode"}


def test_change_theme_blocking_uses_blocking_theme_lookup(monkeypatch):
    find_theme = Mock(
        return_value={"success": 1, "data": {"id": "999", "name": "Dark Mode"}}
    )
    publish = Mock(return_value={"success": 1, "payload": {"request_id": 1}})
    monkeypatch.setattr(themes, "_findTheme_blocking", find_theme)
    monkeypatch.setattr(themes, "_publish_ls_requests", publish)

    data_fb = {"FacebookID": "bot"}
    result = themes._changeTheme_blocking(data_fb, "thread", "Dark Mode")

    find_theme.assert_called_once_with(data_fb, "Dark Mode")
    publish.assert_called_once()
    assert result["success"] == 1
    assert result["data"]["themeID"] == "999"


@pytest.mark.asyncio
async def test_func_normalizes_missing_optional_arguments_before_delegating():
    result = await themes.func({"FacebookID": "bot"})

    assert result["error"] == 1
    assert result["messages"] == "threadID is required."
