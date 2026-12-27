from __future__ import annotations

import json
from unittest.mock import Mock, patch

import httpx
import pytest

from _features._thread import (
    _addAdmin,
    _all_thread_data,
    _changeEmoji,
    _changeNameThread,
    _changeNickname,
)
from _messaging import _unsend
from _messaging._listening import listeningEvent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "module, args",
    [
        (_unsend, ("mid.1",)),
        (_addAdmin, ("thread", "user", False)),
        (_changeEmoji, ("thread", "👍")),
        (_changeNameThread, ("thread", "Nhóm")),
        (_changeNickname, ("thread", "user", "Bạn")),
    ],
    ids=["unsend", "admin", "emoji", "name", "nickname"],
)
@pytest.mark.parametrize(
    "body, outcome",
    [
        ({"success": False, "payload": {"success": True}}, "error"),
        ({"success": True, "payload": {"success": False}}, "error"),
        ({"success": True, "errors": [{"message": "denied"}]}, "error"),
        ({"success": True, "payload": {"errors": [{"code": 42}]}}, "error"),
        ({"success": True, "error": 42}, "error"),
        ({"success": True, "payload": {"error": 42}}, "error"),
        ({"error": 0, "errors": [], "payload": {"success": True}}, "success"),
        ({}, "success"),
    ],
    ids=[
        "root-false",
        "payload-false",
        "root-errors",
        "payload-errors",
        "root-error",
        "payload-error",
        "confirmed",
        "legacy-empty",
    ],
)
async def test_messaging_mutation_response(mock_dataFB, module, args, body, outcome):
    respond = Mock(
        return_value=httpx.Response(200, text="for (;;);" + json.dumps(body))
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if module is _unsend:
            result = await module.func(*args, mock_dataFB, client=client)
            assert result[outcome] == 1
            assert set(result) == {outcome, "messages"}
            assert result["messages"]
        else:
            result = await module.func(mock_dataFB, *args, client=client)
            assert result["status"] == outcome
            assert result["message"]
    respond.assert_called_once()
    assert respond.call_args.args[0].method == "POST"


def test_nested_admin_code_keeps_the_specific_permission_error():
    result = _addAdmin._parse_result(
        {"success": False, "payload": {"error": 1976004}}, True
    )
    assert result == {"status": "error", "message": "Bạn không phải là quản trị viên."}


def test_unsend_never_returns_a_structured_error_as_the_message():
    failure = {"success": False, "errorDescription": {"metadata": "PRIVATE_FIXTURE"}}
    result = _unsend._parse_response(json.dumps({"payload": failure}))
    assert result["error"] == 1
    assert isinstance(result["messages"], str)
    assert "PRIVATE_FIXTURE" not in result["messages"]


def _batch(nodes):
    threads = {"sync_sequence_id": "42", "nodes": nodes}
    return {"o0": {"data": {"viewer": {"message_threads": threads}}}}


def test_empty_error_list_and_zero_error_count_are_not_batch_failures():
    batch = _batch([])
    batch["o0"]["errors"] = []
    text = json.dumps(batch) + '\n{"error_results":"0","successful_results":"1"}'
    result = _all_thread_data._build_result(httpx.Response(200, text=text), 0)
    assert result["last_seq_id"] == 42


@pytest.mark.asyncio
async def test_bad_nodes_do_not_hide_valid_threads_or_block_mqtt(mock_dataFB):
    batch = _batch(
        [
            None,
            123,
            {"thread_key": None},
            {"thread_key": []},
            {"thread_key": {"thread_fbid": {}}},
            {"thread_key": {"thread_fbid": " "}},
            {
                "thread_key": {"thread_fbid": 7},
                "name": "Nhóm",
                "thread_admins": [{"id": 11}],
            },
            {"thread_key": {"thread_fbid": "8"}},
        ]
    )
    response = httpx.Response(
        200,
        text="for (;;);"
        + json.dumps(batch)
        + '\n{"error_results":0,"successful_results":1}',
    )
    listener = listeningEvent(mock_dataFB)
    client = Mock()
    with patch.object(_all_thread_data, "_post_graphqlbatch", return_value=response):
        assert listener._publish_pending_queue(client)

    client.publish.assert_called_once()
    queue = json.loads(client.publish.call_args.args[1])
    assert queue["initial_titan_sequence_id"] == 42
    assert listener._sequence_error is None
    assert listener.fbt["dataAllThread"] == {
        "threadIDList": ["7", "8"],
        "threadNameList": ["Nhóm", None],
        "countThread": 2,
    }
    admins = await _all_thread_data.features(listener.fbt["dataGet"], 7, "getAdmin")
    assert admins == {"adminThreadList": ["11"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "admins", "members"),
    [
        ({}, 0, 0),
        ({"thread_admins": None, "all_participants": None}, 0, 0),
        (
            {
                "thread_admins": None,
                "all_participants": {
                    "edges": [{"node": {"messaging_actor": {"id": "002"}}}]
                },
            },
            0,
            1,
        ),
        ({"thread_admins": [{"id": 11}], "all_participants": None}, 1, 0),
        ({"thread_admins": [], "all_participants": {"edges": None}}, 0, 0),
        ({"thread_admins": "bad", "all_participants": ["bad"]}, 0, 0),
        ({"thread_admins": {"id": 11}, "all_participants": {"edges": "bad"}}, 0, 0),
    ],
)
async def test_nullable_thread_lists_are_independent(details, admins, members):
    thread = {
        "thread_key": {"thread_fbid": "7"},
        "name": "Nhóm thử",
        "messages_count": 9,
        "customization_info": {"emoji": "🌱"},
        "approval_mode": True,
        "joinable_mode": {"mode": 0},
        **details,
    }
    result = _all_thread_data._build_result(
        httpx.Response(200, json=_batch([thread])), 0
    )
    assert result["last_seq_id"] == 42
    data = result["dataGet"]
    assert await _all_thread_data.features(data, 7, "getAdmin") == {
        "adminThreadList": ["11"] if admins else []
    }
    info = await _all_thread_data.features(data, 7, "threadInfomation")
    assert info == {
        "nameThread": "Nhóm thử",
        "IDThread": 7,
        "emojiThread": "🌱",
        "messageCount": 9,
        "adminThreadCount": admins,
        "memberCount": members,
        "approvalMode": "Bật",
        "joinableMode": "Tắt",
        "urlJoinableThread": None,
    }
    exported = await _all_thread_data.features(data, "7", "exportMemberListToJson")
    member_ids = [key for item in exported for key in json.loads(item)]
    assert member_ids == (["002"] if members else [])


@pytest.mark.asyncio
async def test_thread_lists_skip_only_unusable_records():
    first = {
        "id": "001",
        "name": "Thủy",
        "url": "https://example.test/user",
        "big_image_src": {"uri": "https://example.test/photo"},
        "gender": "FEMALE",
        "username": "user",
    }
    last = {"id": 22, "name": "Hòa", "big_image_src": "bad"}
    bad_ids = (None, "", " ", True, 1.5, [], {})
    invalid = [None, {}, "bad", *({"id": value} for value in bad_ids)]
    admins = [first, *invalid, last, first]
    edges = [
        {"node": {"messaging_actor": first}},
        None,
        "bad",
        {"node": None},
        {"node": "bad"},
        *({"node": {"messaging_actor": actor}} for actor in invalid),
        {"node": {"messaging_actor": last}},
    ]
    thread = {
        "thread_key": {"thread_fbid": 7},
        "thread_admins": admins,
        "all_participants": {"edges": edges},
    }
    data = json.dumps(_batch([thread]))
    assert await _all_thread_data.features(data, "7", "getAdmin") == {
        "adminThreadList": ["001", "22", "001"]
    }
    info = await _all_thread_data.features(data, "7", "threadInfomation")
    # Counts describe the loaded lists even when an ID is unavailable.
    assert (info["adminThreadCount"], info["memberCount"]) == (len(admins), len(edges))
    exported = await _all_thread_data.features(data, "7", "exportMemberListToJson")
    assert len(exported) == 2
    assert json.loads(exported[0]) == {
        "001": {
            "idFacebook": "001",
            "nameFB": "Thủy",
            "profileUrl": "https://example.test/user",
            "avatarUrl": "https://example.test/photo",
            "gender": "FEMALE",
            "usernameFB": "user",
        }
    }
    member = json.loads(exported[1])["22"]
    assert member["idFacebook"] == "22"
    assert member["nameFB"] == "Hòa"
    assert member["avatarUrl"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"text": "Không dùng tên lồng"}, None),
        (["https://example.test/avatar"], None),
        (True, None),
        (42, None),
        (None, None),
        ("", ""),
        ("  Nhóm 🌱  ", "  Nhóm 🌱  "),
    ],
)
async def test_names_preserve_strings_but_avatars_require_urls(value, expected):
    avatar = "https://example.test/photo"
    actors = [
        {"id": "007", "name": value, "big_image_src": {"uri": avatar}},
        {"id": 8, "name": "Thủy", "big_image_src": {"uri": value}},
    ]
    thread = {
        "thread_key": {"thread_fbid": 7},
        "name": value,
        "all_participants": {
            "edges": [{"node": {"messaging_actor": actor}} for actor in actors]
        },
    }
    batch = _batch([thread])
    result = _all_thread_data._build_result(httpx.Response(200, json=batch), 0)
    assert result["dataAllThread"]["threadNameList"] == [expected]
    data = result["dataGet"]
    assert json.loads(data) == batch

    info = await _all_thread_data.features(data, 7, "threadInfomation")
    assert info["nameThread"] == expected
    assert info["memberCount"] == 2
    exported = await _all_thread_data.features(data, 7, "exportMemberListToJson")
    first, second = [json.loads(entry) for entry in exported]
    assert first["007"]["nameFB"] == expected
    assert first["007"]["avatarUrl"] == avatar
    assert second["8"]["nameFB"] == "Thủy"
    assert second["8"]["avatarUrl"] is None


async def _export_member_with_avatar(url):
    actor = {"id": "007", "name": "Bình", "big_image_src": {"uri": url}}
    thread = {
        "thread_key": {"thread_fbid": 7},
        "all_participants": {"edges": [{"node": {"messaging_actor": actor}}]},
    }
    data = json.dumps(_batch([thread]))
    exported = await _all_thread_data.features(data, 7, "exportMemberListToJson")
    (entry,) = exported
    return json.loads(entry)["007"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "//cdn.example.test/photo",
        "https:///photo",
        "javascript:alert(1)",
        "data:image/png;base64,AQ==",
        "file:///photo",
        "https://user:pass@cdn.example.test/photo",
        "https://@cdn.example.test/photo",
        "https://bad..host/photo",
        "https://bad%20host/photo",
        "https://[invalid]/photo",
        "https://[::1]junk/photo",
        "https://[::1]junk:443/photo",
        "https://cdn[::1]/photo",
        "https://[::1]]/photo",
        "https://999.1.2.3/photo",
        "https://cdn.example.test:/photo",
        "https://cdn.example.test:0/photo",
        "https://cdn.example.test:65536/photo",
        "https://cdn.example.test:bad/photo",
        " https://cdn.example.test/photo",
        "https://cdn.example.test/a b",
        "https://cdn.example.test/a\\b",
        "https://cdn.example.test/a\r\nb",
        "https://cdn.example.test/a\x7f",
        "https://cdn.example.test/%xx",
        "https://cdn.example.test/a[abc",
        "https://cdn.example.test/one#two#three",
    ],
)
async def test_invalid_avatar_url_only_removes_the_url(url):
    member = await _export_member_with_avatar(url)
    assert member["nameFB"] == "Bình"
    assert member["avatarUrl"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "HTTPS://CDN.example.test:443/img%20x?sig=x%2fY%2B+Z&v=2&v=1",
        "http://cdn.example.test:8080/photo",
        "https://ảnh.example.test/đại-diện",
        "https://[2001:db8::1]/image",
        "https://[2001:DB8::1]:8443/photo?sig=x%2fY%2B+Z&v=2&v=1",
        "http://[::ffff:192.0.2.128]:8080/photo",
        "https://cdn.example.test/a%5B1%5D?sig=%23value#preview",
    ],
)
async def test_avatar_url_is_preserved_verbatim(url):
    member = await _export_member_with_avatar(url)
    assert member["avatarUrl"] == url


@pytest.mark.asyncio
@pytest.mark.parametrize("nodes", [None, {}, 123])
async def test_optional_nodes_do_not_prevent_async_sequence_refresh(mock_dataFB, nodes):
    listener = listeningEvent(mock_dataFB)
    response = httpx.Response(200, json=_batch(nodes))
    with patch.object(
        _all_thread_data, "_post_graphqlbatch_async", return_value=response
    ):
        assert await listener.get_last_seq_id() == 42
    assert listener._sequence_error is None
    assert listener.fbt["dataAllThread"]["countThread"] == 0


@pytest.mark.parametrize("level", ["root", "o0", "before", "after", "no-success"])
def test_failed_batch_cannot_publish_partial_or_previous_sequence(
    mock_dataFB, level, capsys
):
    batch = _batch([])
    error = {"errors": [{"message": "network PRIVATE_FIXTURE"}]}
    if level == "root":
        batch.update(error)
    if level == "o0":
        batch["o0"].update(error)
    text = json.dumps(batch)
    if level == "before":
        text = json.dumps(error) + "\n" + text
    if level == "after":
        text += '\n{"error_results":1,"successful_results":0}'
    if level == "no-success":
        text += '\n{"successful_results":0}'

    listener = listeningEvent(mock_dataFB)
    listener.lastSeqID = 17
    client = Mock()
    response = httpx.Response(200, text=text)
    with patch.object(_all_thread_data, "_post_graphqlbatch", return_value=response):
        assert not listener._publish_pending_queue(client)

    assert listener.lastSeqID == 17
    assert listener.fbt == {}
    assert listener._sequence_error not in {None, "network"}
    client.publish.assert_not_called()
    client.disconnect.assert_called_once_with()
    assert "PRIVATE_FIXTURE" not in capsys.readouterr().out


def test_invalid_refresh_cannot_replace_last_good_snapshot(mock_dataFB):
    listener = listeningEvent(mock_dataFB)
    listener.lastSeqID = 17
    previous = {"last_seq_id": 17}
    listener.fbt = previous
    client = Mock()
    with patch.object(_all_thread_data, "func_blocking", return_value={"nodes": []}):
        assert not listener._publish_pending_queue(client)
    assert listener.fbt is previous
    assert listener.lastSeqID == 17
    client.publish.assert_not_called()


@pytest.mark.parametrize("bad_value", [None, -1, "invalid"])
def test_thread_batch_requires_a_valid_sequence(bad_value):
    batch = _batch([None])
    batch["o0"]["data"]["viewer"]["message_threads"]["sync_sequence_id"] = bad_value
    with pytest.raises(ValueError, match="sync_sequence_id"):
        _all_thread_data._build_result(httpx.Response(200, json=batch), 0)
