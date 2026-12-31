import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from _core import _utils
from _core._traffic import TransportError
from _messaging import _createNotes as notes
from _messaging._createNotes import _normalize_privacy


def test_normalize_privacy():
    assert _normalize_privacy("EVERYONE") == "FRIENDS"
    assert _normalize_privacy("PUBLIC") == "FRIENDS"
    assert _normalize_privacy("FRIENDS") == "FRIENDS"
    assert _normalize_privacy(None) == "FRIENDS"


def test_recreate_note_blocking_uses_only_blocking_operations(monkeypatch):
    delete_note = Mock(return_value={"success": 1, "data": {"id": "old-note"}})
    create_note = Mock(return_value={"success": 1, "data": {"id": "new-note"}})
    monkeypatch.setattr(notes, "_deleteNote_blocking", delete_note)
    monkeypatch.setattr(notes, "_createNote_blocking", create_note)

    result = notes.re_createNote_blocking(
        {"FacebookID": "bot"}, "old-note", "Nội dung mới", privacy="FRIENDS"
    )

    delete_note.assert_called_once_with({"FacebookID": "bot"}, "old-note")
    create_note.assert_called_once_with(
        {"FacebookID": "bot"}, "Nội dung mới", privacy="FRIENDS"
    )
    assert result == {
        "success": 1,
        "messages": "Tạo lại note thành công.",
        "data": {"deleted": {"id": "old-note"}, "created": {"id": "new-note"}},
    }


def test_recreate_note_blocking_stops_when_delete_fails(monkeypatch):
    error = {"error": 1, "messages": "Không thể xoá note."}
    create_note = Mock()
    monkeypatch.setattr(notes, "_deleteNote_blocking", Mock(return_value=error))
    monkeypatch.setattr(notes, "_createNote_blocking", create_note)

    assert notes.re_createNote_blocking({}, "old-note", "Nội dung mới") is error
    create_note.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
@pytest.mark.parametrize(
    ("old_id", "text"),
    [
        ("old-note", ""),
        ("old-note", " \n\t"),
        ("old-note", None),
        ("old-note", 123),
        ("", "Nội dung mới"),
        (" \t", "Nội dung mới"),
        (None, "Nội dung mới"),
        (123, "Nội dung mới"),
    ],
)
async def test_recreate_note_rejects_invalid_input_before_io(
    monkeypatch, mock_dataFB, blocking, old_id, text
):
    send = _mock_note_requests(
        monkeypatch, blocking, AssertionError("Đầu vào không hợp lệ vẫn gửi yêu cầu.")
    )

    if blocking:
        result = notes.re_createNote_blocking(mock_dataFB, old_id, text)
    else:
        result = await notes.func(
            mock_dataFB, action="recreate", oldNoteID=old_id, newText=text
        )

    send.assert_not_called()
    assert result["error"] == 1
    assert result["messages"]
    assert "deleted" not in result


def _mock_note_requests(monkeypatch, blocking, *responses):
    replies = []
    for response in responses:
        if not isinstance(response, BaseException):
            response = httpx.Response(
                200,
                request=httpx.Request("POST", "https://example.test/"),
                text="for (;;);" + json.dumps(response),
            )
        replies.append(response)
    send = (Mock if blocking else AsyncMock)(side_effect=replies)
    monkeypatch.setattr(_utils, "post_blocking" if blocking else "post_async", send)
    return send


@pytest.mark.asyncio
@pytest.mark.parametrize("has_notes", [False, True])
async def test_check_note_preserves_explicit_boolean(
    monkeypatch, mock_dataFB, has_notes
):
    info = {"has_notes": has_notes}
    reply = {"data": {"viewer": {"notes_management_info": info}}}
    _mock_note_requests(monkeypatch, False, reply)

    result = await notes.func(mock_dataFB, action="check")

    assert result["success"] == 1
    assert result["data"]["has_notes"] is has_notes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"error": 1},
        {"data": {"viewer": {"notes_management_info": {}}}},
        {"data": {"viewer": {"notes_management_info": {"has_notes": None}}}},
        {"data": {"viewer": {"notes_management_info": {"has_notes": 0}}}},
        {"data": {"viewer": {"notes_management_info": {"has_notes": "false"}}}},
        {
            "error": 1,
            "data": {"viewer": {"notes_management_info": {"has_notes": False}}},
        },
    ],
)
async def test_check_note_rejects_unconfirmed_status(monkeypatch, mock_dataFB, reply):
    _mock_note_requests(monkeypatch, False, reply)

    result = await notes.checkNote(mock_dataFB)

    assert result["error"] == 1
    assert result["messages"]
    assert "success" not in result


@pytest.mark.parametrize("status", [None, {"id": "current"}])
def test_blocking_check_note_preserves_explicit_status(
    monkeypatch, mock_dataFB, status
):
    actor = {"msgr_user_rich_status": status}
    _mock_note_requests(monkeypatch, True, {"data": {"viewer": {"actor": actor}}})

    result = notes._checkNote_blocking(mock_dataFB)

    assert result["success"] == 1
    assert result["data"] == status


def test_blocking_check_note_rejects_missing_status(monkeypatch, mock_dataFB):
    _mock_note_requests(monkeypatch, True, {"data": {"viewer": {"actor": {}}}})

    result = notes._checkNote_blocking(mock_dataFB)

    assert result["error"] == 1
    assert result["messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "field", "blocking"),
    [
        (notes.createNote, "Text", False),
        (notes._createNote_blocking, "Text", True),
        (notes.deleteNote, "noteID", False),
        (notes._deleteNote_blocking, "noteID", True),
    ],
)
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("", "cannot be empty."),
        (" \n\t", "cannot be empty."),
        (None, "must be a string."),
        (123, "must be a string."),
    ],
)
async def test_standalone_note_mutation_rejects_invalid_input_before_io(
    monkeypatch, mock_dataFB, operation, field, blocking, value, reason
):
    send = _mock_note_requests(
        monkeypatch, blocking, AssertionError("Đầu vào không hợp lệ vẫn gửi yêu cầu.")
    )

    if blocking:
        result = operation(mock_dataFB, value)
    else:
        result = await operation(mock_dataFB, value)

    send.assert_not_called()
    assert result == {"error": 1, "messages": f"{field} {reason}"}


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
@pytest.mark.parametrize(
    "reply",
    [
        None,
        [],
        {"error": 1, "data": {"xfb_rich_status_delete": {"id": "old-note"}}},
        {"data": {"xfb_rich_status_delete": [None]}},
        {"data": {"xfb_rich_status_delete": {"id": "old", "error": "FAILED"}}},
        {"data": {"xfb_rich_status_delete": {"message": "permission denied"}}},
        {"data": {"xfb_rich_status_delete": {"errorDescription": "denied"}}},
        {"data": {"xfb_rich_status_delete": {"user_errors": [{"message": "denied"}]}}},
        {"data": {"xfb_rich_status_delete": {"id": "old", "errors": ["denied"]}}},
        {
            "data": {
                "xfb_rich_status_delete": {"success": True, "user_errors": ["denied"]}
            }
        },
        {"data": {"xfb_rich_status_delete": {"status": {"message": "denied"}}}},
        {"data": {"xfb_rich_status_delete": {"status": "DENIED"}}},
        {"data": {"xfb_rich_status_delete": {"status": "CREATED"}}},
    ],
)
async def test_recreate_note_stops_on_unconfirmed_deletion(
    monkeypatch, mock_dataFB, blocking, reply
):
    send = _mock_note_requests(
        monkeypatch, blocking, reply, AssertionError("Tạo note khi chưa xác nhận xoá.")
    )

    if blocking:
        result = notes.re_createNote_blocking(mock_dataFB, "old-note", "Nội dung mới")
    else:
        result = await notes.recreateNote(mock_dataFB, "old-note", "Nội dung mới")

    assert send.call_count == 1
    assert result["error"] == 1
    assert "deleted" not in result


@pytest.mark.asyncio
async def test_recreate_note_ignores_deep_unrelated_fields(monkeypatch, mock_dataFB):
    node = {"id": "old"}
    for _ in range(550):
        node = {"extra": node}
    post = AsyncMock(return_value={"data": {"xfb_rich_status_delete": node}})
    monkeypatch.setattr(notes, "post_graphql", post)
    result = await notes.recreateNote(mock_dataFB, "old", "Nội dung mới")
    post.assert_awaited_once()
    assert result["error"] == 1
    assert "deleted" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "confirmation", [True, {"success": True}, {"status": "DELETED"}, {"id": 42}]
)
async def test_recreate_note_accepts_explicit_confirmation(
    monkeypatch, mock_dataFB, confirmation
):
    send = _mock_note_requests(
        monkeypatch,
        False,
        {"data": {"xfb_rich_status_delete": confirmation}},
        {"data": {"xfb_rich_status_create": {"status": {"id": "new"}}}},
    )
    result = await notes.recreateNote(mock_dataFB, "42", "Nội dung mới")
    assert result["success"] == 1
    assert send.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
@pytest.mark.parametrize(
    "failure",
    [
        {"errors": [{"message": "Tạo bị từ chối.", "code": 42}]},
        {"error": 1, "data": {"xfb_rich_status_create": {"status": {"id": "new"}}}},
        {"data": None},
        None,
        [],
        {"data": {"xfb_rich_status_create": {"status": [None]}}},
        {"data": {"xfb_rich_status_create": {"status": "DELETED"}}},
        {
            "data": {
                "xfb_rich_status_create": {
                    "status": {"id": "new", "errors": ["denied"]}
                }
            }
        },
        {"data": {"xfb_rich_status_create": {"status": {"message": "denied"}}}},
        {
            "data": {
                "xfb_rich_status_create": {"status": {"id": "new"}, "success": False}
            }
        },
        {
            "data": {
                "xfb_rich_status_create": {
                    "status": {"id": "new"},
                    "error_message": "ERROR",
                }
            }
        },
    ],
)
async def test_recreate_note_reports_deletion_and_preserves_create_error(
    monkeypatch, mock_dataFB, blocking, failure
):
    text = "  Nội dung mới\n"
    send = _mock_note_requests(
        monkeypatch,
        blocking,
        {"data": {"xfb_rich_status_delete": {"id": "old-note", "error": False}}},
        failure,
    )

    if blocking:
        result = notes.re_createNote_blocking(mock_dataFB, "old-note", text)
    else:
        result = await notes.recreateNote(mock_dataFB, "old-note", text)

    assert send.call_count == 2
    deleted, created = [
        json.loads(call.args[0]["data"]["variables"])["input"]
        for call in send.call_args_list
    ]
    assert deleted["rich_status_id"] == "old-note"
    assert created["description" if blocking else "text"] == text
    assert result["error"] == 1
    assert result["deleted"] is True
    if not isinstance(failure, dict) or "error" in failure:
        assert result["messages"]
    elif "errors" in failure:
        assert result["messages"] == failure["errors"][0]["message"]
        assert result["details"] == failure["errors"][0]
    else:
        assert result["raw"] == failure


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
@pytest.mark.parametrize("after_delete", [False, True], ids=["delete", "create"])
async def test_recreate_note_preserves_transport_error(
    monkeypatch, mock_dataFB, blocking, after_delete
):
    error = TransportError("rate_limited", retry_after=17)
    deleted = {"data": {"xfb_rich_status_delete": {"id": "old-note"}}}
    replies = [deleted, error] if after_delete else [error]
    send = _mock_note_requests(monkeypatch, blocking, *replies)

    with pytest.raises(TransportError) as caught:
        if blocking:
            notes.re_createNote_blocking(mock_dataFB, "old-note", "Nội dung mới")
        else:
            await notes.recreateNote(mock_dataFB, "old-note", "Nội dung mới")

    assert send.call_count == len(replies)
    assert caught.value is error
    assert caught.value.reason == "rate_limited"
    assert caught.value.retry_after == 17
    assert getattr(caught.value, "deleted", False) is after_delete


@pytest.mark.asyncio
async def test_recreate_note_propagates_cancellation_during_create(
    monkeypatch, mock_dataFB
):
    send = _mock_note_requests(
        monkeypatch,
        False,
        {"data": {"xfb_rich_status_delete": {"id": "old-note"}}},
        asyncio.CancelledError(),
    )

    with pytest.raises(asyncio.CancelledError):
        await notes.recreateNote(mock_dataFB, "old-note", "Nội dung mới")
    assert send.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"data": None},
        {"data": {"other": {}}},
        {"data": {"xfb_rich_status_create": {}}},
        {"data": {"xfb_rich_status_create": {"status": False}}},
        {"data": {"xfb_rich_status_create": {"status": "FAILED"}}},
        {"data": {"xfb_rich_status_create": {"status": {"__typename": "RichStatus"}}}},
    ],
)
async def test_create_note_rejects_missing_mutation_node(
    monkeypatch, mock_dataFB, response
):
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(notes, "post_graphql", post)

    result = await notes.createNote(mock_dataFB, "Nội dung note")

    assert result["error"] == 1
    assert result["raw"] == response
    assert post.await_args.kwargs["retries"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {},
        {"data": None},
        {"data": {"other": {}}},
        {"data": {"xfb_rich_status_delete": {}}},
        {"data": {"xfb_rich_status_delete": {"success": False}}},
        {"data": {"xfb_rich_status_delete": {"status": "ERROR"}}},
        {"data": {"xfb_rich_status_delete": {"__typename": "RichStatusPayload"}}},
    ],
)
async def test_delete_note_rejects_missing_mutation_node(
    monkeypatch, mock_dataFB, response
):
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(notes, "post_graphql", post)

    result = await notes.deleteNote(mock_dataFB, "note-id")

    assert result["error"] == 1
    assert result["raw"] == response
    assert post.await_args.kwargs["retries"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "response"),
    [
        pytest.param(
            "create",
            {
                "data": {"xfb_rich_status_create": {"status": {"id": "new-note"}}},
                "errors": [{"message": "Tạo note bị từ chối."}],
            },
            id="create",
        ),
        pytest.param(
            "delete",
            {
                "data": {"xfb_rich_status_delete": {"id": "old-note"}},
                "errors": [{"message": "Xoá note bị từ chối."}],
            },
            id="delete",
        ),
    ],
)
async def test_note_mutations_prioritize_graphql_errors(
    monkeypatch, mock_dataFB, operation, response
):
    monkeypatch.setattr(notes, "post_graphql", AsyncMock(return_value=response))

    if operation == "create":
        result = await notes.createNote(mock_dataFB, "Nội dung note")
    else:
        result = await notes.deleteNote(mock_dataFB, "old-note")

    assert result["error"] == 1
    assert result["messages"] == response["errors"][0]["message"]


@pytest.mark.asyncio
async def test_note_mutations_preserve_success_shape_and_use_unique_ids(
    monkeypatch, mock_dataFB
):
    generated_ids = iter(["create-mutation", "create-session", "delete-mutation"])
    monkeypatch.setattr(notes, "generate_client_id", lambda: next(generated_ids))
    post = AsyncMock(
        side_effect=[
            {"data": {"xfb_rich_status_create": {"status": {"id": "new-note"}}}},
            {"data": {"xfb_rich_status_delete": {"id": "old-note"}}},
        ]
    )
    monkeypatch.setattr(notes, "post_graphql", post)

    text = "  Nội dung note\n"
    created = await notes.createNote(mock_dataFB, text)
    deleted = await notes.deleteNote(mock_dataFB, "old-note")

    assert created == {
        "success": 1,
        "messages": "Tạo note mới thành công.",
        "data": {"xfb_rich_status_create": {"status": {"id": "new-note"}}},
    }
    assert deleted == {
        "success": 1,
        "messages": "Xoá note thành công.",
        "data": {"xfb_rich_status_delete": {"id": "old-note"}},
    }
    create_input = post.await_args_list[0].args[3]["input"]
    delete_input = post.await_args_list[1].args[3]["input"]
    assert create_input["text"] == text
    assert create_input["client_mutation_id"] == "create-mutation"
    assert create_input["session_id"] == "create-session"
    assert delete_input["client_mutation_id"] == "delete-mutation"
    assert create_input["client_mutation_id"] != delete_input["client_mutation_id"]
    assert all(call.kwargs["retries"] == 0 for call in post.await_args_list)


@pytest.mark.asyncio
async def test_create_note_transport_does_not_retry_ambiguous_timeout(
    monkeypatch, mock_dataFB
):
    transport = _mock_note_requests(
        monkeypatch, False, httpx.ReadTimeout("request timed out")
    )

    result = await notes.createNote(mock_dataFB, "Nội dung note")

    assert result["error"] == 1
    assert transport.await_count == 1


def test_blocking_note_mutations_disable_retry(monkeypatch, mock_dataFB):
    create_response = {
        "data": {"xfb_rich_status_create": {"status": {"id": "new-note"}}}
    }
    delete_response = {"data": {"xfb_rich_status_delete": {"id": "old-note"}}}
    generated_ids = iter(["create-mutation", "create-session", "delete-mutation"])
    monkeypatch.setattr(notes, "generate_client_id", lambda: next(generated_ids))
    post = Mock(side_effect=[create_response, delete_response])
    monkeypatch.setattr(notes, "post_graphql_blocking", post)

    text = "  Nội dung note\n"
    notes._createNote_blocking(mock_dataFB, text)
    notes._deleteNote_blocking(mock_dataFB, "old-note")

    assert all(call.kwargs["retries"] == 0 for call in post.call_args_list)
    variables = [call.args[3] for call in post.call_args_list]
    assert variables[0]["input"]["description"] == text
    mutation_ids = [item["input"]["client_mutation_id"] for item in variables]
    assert mutation_ids == ["create-mutation", "delete-mutation"]
