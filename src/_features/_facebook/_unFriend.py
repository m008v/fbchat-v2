import json
import base64
from typing import Any

import httpx

from _core._utils import formAll, post_form_json_async
from _features._facebook._mutation import mutation_node

_URL = "https://www.facebook.com/api/graphql/"
_DOC_ID = 8752443744796374


def _build_form(
    dataFB: dict[str, Any], friendID: str
) -> dict[str, Any]:  # Mã hóa ID người cần hủy kết bạn.
    if not str(friendID).strip():
        raise ValueError("ID bạn bè không được để trống.")
    friend_Params = f"restrictedUserNode{friendID}"
    friendID_Base64 = base64.b64encode(friend_Params.encode()).decode()
    data_form = formAll(dataFB, "FriendingCometUnfriendMutation", _DOC_ID)
    data_form["variables"] = json.dumps(
        {
            "input": {
                "source": "friending_jewel",
                "unfriended_user_id": friendID_Base64,
                "actor_id": dataFB["FacebookID"],
                "client_mutation_id": "1",
            },
            "scale": 3,
        },
        separators=(",", ":"),
    )
    return data_form


def _parse_result(payload: dict[str, Any]) -> dict[str, Any]:  # Xác nhận hủy kết bạn.
    node, message = mutation_node(payload, "friend_remove")
    if node.get("success") is not True or _has_failed_success(payload.get("data")):
        return {
            "error": 1,
            "messages": message or "Facebook không phản hồi hợp lệ.",
        }
    return {"success": 1, "messages": "Xóa bạn bè thành công!"}


def _has_failed_success(value: object) -> bool:  # Tìm cờ báo lỗi ở mọi cấp dữ liệu.
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if "success" in item and not item["success"]:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


async def func(
    dataFB: dict[str, Any],
    friendID: str,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:  # Hủy kết bạn theo ID người dùng.
    payload = await post_form_json_async(
        _URL,
        _build_form(dataFB, friendID),
        dataFB["cookieFacebook"],
        client=client,
    )
    return _parse_result(payload)
