"""
Đường dẫn file:
  src/_messaging/_createNotes.py

Mục đích:
  - Tạo hoặc cập nhật ghi chú (notes) trên Messenger.

Cách hoạt động:
  - Nạp dependency/guard cần thiết, thực hiện các async HTTP requests tới API nội bộ hoặc GraphQL của Facebook.
  - Các thao tác request đều phải thông qua httpx.AsyncClient và module _core._utils để bảo đảm an toàn kết nối.
  - Payload gửi đi/nhận về được xử lý JSON cẩn thận, bắt lỗi try-except đầy đủ để tránh crash hệ thống.

File liên quan:
  - src/main.py và các entrypoint khác.
  - Phụ thuộc vào _core._session, _core._utils để khởi tạo và thao tác HTTP.

Author: @m008v (MinhHuyDev)
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from _core._graphql import (
    GRAPHQL_RETRIES,
    GRAPHQL_TIMEOUT as GRAPHQL_TIMEOUT,
    graphql_error,
    invalid_response,
    post_graphql,
    post_graphql_blocking,
)
from _core._traffic import TransportError
from _core._utils import generate_client_id

# =====================================================================
# Messenger Notes (the temporary status-like notes shown in Messenger)
# Converted from ws3-fca/src/deltas/apis/messaging/notes.js
# =====================================================================

PRIVACY_ALIASES = {
    "EVERYONE": "FRIENDS",  # Messenger Notes hiện trả/nhận visibility FRIENDS
    "PUBLIC": "FRIENDS",
}
GRAPHQL_MUTATION_RETRIES = 0
_CHECK_NOTE = ("MWInboxTrayNoteCreationDialogQuery", 30899655739648624)
_CREATE_NOTE = (
    "MWInboxTrayNoteCreationDialogCreationStepContentMutation",
    24060573783603122,
)
_DELETE_NOTE = ("useMWInboxTrayDeleteNoteMutation", 9532619970198958)


def _normalize_privacy(privacy: str | None) -> str:  # Chuẩn hóa quyền xem ghi chú.
    return PRIVACY_ALIASES.get(
        str(privacy or "FRIENDS").upper(), str(privacy or "FRIENDS").upper()
    )


def _validate_note_field(
    field: str, value: object
) -> dict[str, Any] | None:  # Kiểm tra trường ghi chú là chuỗi không trống.
    if not isinstance(value, str):
        return {"error": 1, "messages": f"{field} must be a string."}
    if not value.strip():
        return {"error": 1, "messages": f"{field} cannot be empty."}
    return None


def _parse_create_response(
    response: dict[str, Any], success_message: str, *, return_full_data: bool
) -> dict[str, Any]:  # Đọc xác nhận tạo ghi chú từ GraphQL.
    failure = graphql_error(response)
    if failure is not None:
        return failure

    data = response.get("data")
    node = data.get("xfb_rich_status_create") if isinstance(data, dict) else None
    status = node.get("status") if isinstance(node, dict) else None
    if status is None or not _confirmed_mutation(node, "created"):
        return invalid_response(
            "Facebook không trả về trạng thái tạo note hợp lệ.", response
        )
    return {
        "success": 1,
        "messages": success_message,
        "data": data if return_full_data else status,
    }


def _parse_delete_response(
    response: dict[str, Any], success_message: str, *, return_full_data: bool
) -> dict[str, Any]:  # Kiểm tra Facebook đã xác nhận xóa ghi chú.
    failure = graphql_error(response)
    if failure is not None:
        return failure

    data = response.get("data")
    node = data.get("xfb_rich_status_delete") if isinstance(data, dict) else None
    if not _confirmed_mutation(node, "deleted"):
        return invalid_response(
            "Facebook không trả về trạng thái xoá note hợp lệ.", response
        )
    return {
        "success": 1,
        "messages": success_message,
        "data": data if return_full_data else node,
    }


def _positive_status(
    value: object, expected: str | None = None
) -> bool:  # Nhận biết các giá trị báo thành công.
    if isinstance(value, str):
        status = value.strip().casefold()
        return status == expected or status in {"1", "true", "ok", "success"}
    return value is True or (type(value) is int and value == 1)


def _mutation_failed(node: dict[str, Any]) -> bool:  # Tìm dấu hiệu ghi chú bị từ chối.
    if "success" in node and not _positive_status(node["success"]):
        return True
    for field in (
        "error",
        "errors",
        "user_errors",
        "error_message",
        "errorDescription",
    ):
        error = node.get(field)
        if isinstance(error, str):
            error = error.strip().casefold() not in {"", "0", "false"}
        if error:
            return True
    return False


def _confirmed_mutation(
    value: object, expected: Literal["created", "deleted"]
) -> bool:  # Kiểm tra xác nhận tạo hoặc xóa ghi chú.
    # Only the payload and its status can confirm a write. Arbitrary nested
    # fields (especially error messages) are not evidence of success.
    if isinstance(value, dict) and "status" in value:
        if _mutation_failed(value):
            return False
        value = value["status"]
    if not isinstance(value, dict):
        return _positive_status(value, expected)
    if "status" in value or _mutation_failed(value):
        return False
    if "success" in value:
        return True
    identifier = value.get("id")
    if isinstance(identifier, str):
        return identifier.strip() not in {"", "0"}
    return type(identifier) is int and identifier > 0


def _create_variables(
    data_fb: dict[str, Any],
    text: str,
    privacy: str,
    *,
    text_field: Literal["text", "description"],
) -> dict[str, Any]:  # Đặt nội dung, quyền xem và thời hạn 24 giờ.
    # The legacy blocking call uses "description", the async API uses "text".
    return {
        "input": {
            "client_mutation_id": generate_client_id(),
            "actor_id": str(data_fb["FacebookID"]),
            text_field: text,
            "duration": 86400,
            "note_type": "TEXT_NOTE",
            "privacy": _normalize_privacy(privacy),
            "session_id": generate_client_id(),
        }
    }


def _delete_variables(
    data_fb: dict[str, Any], note_id: str
) -> dict[str, Any]:  # Ghép ID tài khoản với ID ghi chú cần xóa.
    return {
        "input": {
            "client_mutation_id": generate_client_id(),
            "actor_id": str(data_fb["FacebookID"]),
            "rich_status_id": note_id,
        }
    }


def _checkNote_blocking(
    dataFB: dict[str, Any],
) -> dict[str, Any]:  # Đọc ghi chú hiện tại nếu có.
    """Kiểm tra note hiện tại của tài khoản đang đăng nhập."""
    response = post_graphql_blocking(
        dataFB, *_CHECK_NOTE, {"scale": 2}, retries=GRAPHQL_RETRIES
    )
    failure = graphql_error(response)
    if failure is not None:
        return failure
    try:
        currentNote = response["data"]["viewer"]["actor"]["msgr_user_rich_status"]
    except (KeyError, TypeError):
        return {"error": 1, "messages": "Facebook không trả về trạng thái note."}
    if currentNote is not None and not isinstance(currentNote, dict):
        return {"error": 1, "messages": "Trạng thái note không hợp lệ."}

    return {
        "success": 1,
        "messages": "Lấy note hiện tại thành công.",
        "data": currentNote,
    }


# ---------------------------------------------------------------------
# CREATE
# ---------------------------------------------------------------------
def _createNote_blocking(
    dataFB: dict[str, Any], text: str, privacy: str = "FRIENDS"
) -> dict[str, Any]:  # Tạo ghi chú đồng bộ và lấy trạng thái mới.
    """Tạo một note mới (mặc định tồn tại 24 giờ)."""
    invalid = _validate_note_field("Text", text)
    if invalid is not None:
        return invalid

    resData = post_graphql_blocking(
        dataFB,
        *_CREATE_NOTE,
        _create_variables(dataFB, text, privacy, text_field="description"),
        retries=GRAPHQL_MUTATION_RETRIES,
    )
    return _parse_create_response(
        resData, "Tạo note thành công.", return_full_data=False
    )


# ---------------------------------------------------------------------
# DELETE
# ---------------------------------------------------------------------
def _deleteNote_blocking(
    dataFB: dict[str, Any],
    noteID: str,
) -> dict[str, Any]:  # Xóa đồng bộ ghi chú theo ID.
    """Xoá note theo ID."""
    invalid = _validate_note_field("noteID", noteID)
    if invalid is not None:
        return invalid

    resData = post_graphql_blocking(
        dataFB,
        *_DELETE_NOTE,
        _delete_variables(dataFB, noteID),
        retries=GRAPHQL_MUTATION_RETRIES,
    )
    return _parse_delete_response(
        resData, "Xoá note thành công.", return_full_data=False
    )


# ---------------------------------------------------------------------
# RECREATE (delete + create)
# ---------------------------------------------------------------------
def _validate_recreate_input(
    old_note_id: object, new_text: object
) -> dict[str, Any] | None:  # Kiểm tra ID và nội dung trước khi xóa.
    """Kiểm tra cả hai bước trước khi xoá vì không thể khôi phục note cũ."""
    return _validate_note_field("noteID", old_note_id) or _validate_note_field(
        "Text", new_text
    )


def _recreate_result(
    deleted: dict[str, Any], created: dict[str, Any]
) -> dict[str, Any]:  # Ghi nhận bước xóa kể cả khi tạo mới thất bại.
    if created.get("error"):
        return {**created, "deleted": True}

    return {
        "success": 1,
        "messages": "Tạo lại note thành công.",
        "data": {
            "deleted": deleted.get("data"),
            "created": created.get("data"),
        },
    }


@contextmanager
def _mark_deleted_on_transport_error() -> Iterator[None]:  # Gắn cờ đã xóa vào lỗi.
    """Giữ nguyên lỗi transport và đánh dấu bước xoá đã được xác nhận."""
    try:
        yield
    except TransportError as error:
        setattr(error, "deleted", True)
        raise


def re_createNote_blocking(
    dataFB: dict[str, Any], oldNoteID: str, newText: str, privacy: str = "FRIENDS"
) -> dict[str, Any]:  # Thay ghi chú theo thứ tự xóa rồi tạo.
    """Xoá note cũ rồi tạo note mới."""
    invalid = _validate_recreate_input(oldNoteID, newText)
    if invalid is not None:
        return invalid

    deleted = _deleteNote_blocking(dataFB, oldNoteID)
    if deleted.get("error"):
        return deleted

    with _mark_deleted_on_transport_error():
        created = _createNote_blocking(dataFB, newText, privacy=privacy)
    return _recreate_result(deleted, created)


# ---------------------------------------------------------------------
# Default entry point (theo style fbchat-v2): func(dataFB, action, ...)
# ---------------------------------------------------------------------


async def checkNote(
    dataFB: dict[str, Any],
) -> dict[str, Any]:  # Kiểm tra tài khoản có ghi chú hay không.
    response = await post_graphql(
        dataFB, *_CHECK_NOTE, {"scale": 2}, retries=GRAPHQL_RETRIES
    )
    failure = graphql_error(response)
    if failure is not None:
        return failure
    try:
        has_note = response["data"]["viewer"]["notes_management_info"]["has_notes"]
    except (KeyError, TypeError):
        has_note = None
    if not isinstance(has_note, bool):
        return {
            "error": 1,
            "messages": "Facebook không xác nhận tài khoản có note hay không.",
        }

    return {
        "success": 1,
        "messages": "Kiểm tra note hiện tại thành công.",
        "data": {"has_notes": has_note},
    }


async def createNote(
    dataFB: dict[str, Any], text: str, privacy: str = "FRIENDS"
) -> dict[str, Any]:  # Tạo ghi chú với quyền xem đã chọn.
    invalid = _validate_note_field("Text", text)
    if invalid is not None:
        return invalid

    resData = await post_graphql(
        dataFB,
        *_CREATE_NOTE,
        _create_variables(dataFB, text, privacy, text_field="text"),
        retries=GRAPHQL_MUTATION_RETRIES,
    )
    return _parse_create_response(
        resData, "Tạo note mới thành công.", return_full_data=True
    )


async def deleteNote(
    dataFB: dict[str, Any], noteID: str
) -> dict[str, Any]:  # Xóa ghi chú theo ID và trả dữ liệu xác nhận.
    invalid = _validate_note_field("noteID", noteID)
    if invalid is not None:
        return invalid

    resData = await post_graphql(
        dataFB,
        *_DELETE_NOTE,
        _delete_variables(dataFB, noteID),
        retries=GRAPHQL_MUTATION_RETRIES,
    )
    return _parse_delete_response(
        resData, "Xoá note thành công.", return_full_data=True
    )


async def recreateNote(
    dataFB: dict[str, Any], oldNoteID: str, newText: str, privacy: str = "FRIENDS"
) -> dict[str, Any]:  # Chỉ tạo bản mới khi đã xóa ghi chú cũ.
    invalid = _validate_recreate_input(oldNoteID, newText)
    if invalid is not None:
        return invalid

    deleted = await deleteNote(dataFB, oldNoteID)
    if deleted.get("error"):
        return deleted

    with _mark_deleted_on_transport_error():
        created = await createNote(dataFB, newText, privacy=privacy)
    return _recreate_result(deleted, created)


async def func(
    dataFB: dict[str, Any], action: str = "check", **kwargs: Any
) -> dict[str, Any]:  # Chọn thao tác kiểm tra, tạo, xóa hoặc thay ghi chú.
    action = (action or "check").lower()
    if action == "check":
        return await checkNote(dataFB)
    if action == "create":
        return await createNote(
            dataFB, kwargs["text"], privacy=kwargs.get("privacy", "FRIENDS")
        )
    if action == "delete":
        return await deleteNote(dataFB, kwargs["noteID"])
    if action == "recreate":
        return await recreateNote(
            dataFB,
            kwargs["oldNoteID"],
            kwargs["newText"],
            privacy=kwargs.get("privacy", "FRIENDS"),
        )
    return {"error": 1, "messages": f"Unknown action: {action}"}


""" Hướng dẫn sử dụng (Tutorial)

* Dữ liệu yêu cầu (args):

     - dataFB: lấy từ _core._session.dataGetHome(setCookies)
     - action: "check" / "create" / "delete" / "recreate"
     - text / privacy / noteID / oldNoteID / newText: tuỳ theo action

* Ví dụ:

     from _core._session import dataGetHome
     from _messaging import _createNotes

     dataFB = await dataGetHome("<cookie Facebook>")
     await _createNotes.checkNote(dataFB)
     await _createNotes.createNote(dataFB, "Hello world", privacy="FRIENDS")
     await _createNotes.deleteNote(dataFB, "<note_id>")
     await _createNotes.recreateNote(dataFB, "<old_note_id>", "New note text")

* Kết quả trả về:
     - { "success": 1, "messages": "...", "data": {...} } khi thành công
     - { "error": 1, "messages": "..." } khi thất bại

* Thông tin tác giả:
     ✓ Convert from ws3-fca (notes.js by @ChoruOfficial) -> fbchat-v2 style
     ✓ Tôn trọng tác giả ❤️
"""
