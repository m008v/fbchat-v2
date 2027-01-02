"""
Đường dẫn file:
  src/_features/_facebook/_blocking.py

Mục đích:
  - Chặn (block) hoặc bỏ chặn (unblock) người dùng trên Facebook.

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

import json
import random
from typing import Any

import httpx

from _core._utils import formAll, post_form_json_async

GRAPHQL_URL = "https://www.facebook.com/api/graphql/"


def _build_request(
    dataFB: dict[str, Any], idUser: str | int, choiceInteract: str
) -> tuple[dict[str, Any], str]:  # Chọn truy vấn chặn hoặc bỏ chặn.
    choice = str(choiceInteract).strip().lower()
    if choice == "block":
        friendly_name = "ProfileCometActionBlockUserMutation"
        doc_id = "6305880099497989"
        variables = {
            "collectionID": None,
            "hasCollectionAndSectionID": False,
            "input": {
                "blocksource": "PROFILE",
                "should_apply_to_later_created_profiles": False,
                "user_id": int(idUser),
                "actor_id": dataFB["FacebookID"],
                "client_mutation_id": str(random.randrange(1025)),
            },
            "scale": 3,
            "sectionID": None,
            "isPrivacyCheckupContext": False,
        }
    elif choice == "unblock":
        friendly_name = "BlockingSettingsBlockMutation"
        doc_id = "6009824239038988"
        variables = {
            "input": {
                "block_action": "UNBLOCK",
                "setting": "USER",
                "target_id": str(idUser),
                "actor_id": dataFB["FacebookID"],
                "client_mutation_id": "1",
            },
            "profile_picture_size": 36,
        }
    else:
        raise ValueError("choiceInteract chỉ nhận 'block' hoặc 'unblock'.")

    data_form = formAll(dataFB, friendly_name, doc_id)
    data_form["variables"] = json.dumps(variables, separators=(",", ":"))
    return data_form, choice


def _parse_response(
    payload: dict[str, Any], choice: str
) -> dict[str, Any]:  # Kiểm tra kết quả chặn hoặc bỏ chặn.
    label = "Chặn" if choice == "block" else "Bỏ chặn"
    errors = payload.get("errors") or []
    message = (
        errors[0].get("message")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict)
        else None
    )
    if errors:
        return {"error": 1, "messages": message or f"{label} người dùng thất bại!"}

    data = payload.get("data")
    if isinstance(data, dict):
        # Tên root có thể đổi theo persisted-doc revision, nhưng phải thuộc đúng
        # họ mutation block/unblock; field không liên quan không được xác nhận.
        for node_name, node in data.items():
            if "block" in str(node_name).casefold() and _is_confirmed_node(node):
                return {
                    "success": 1,
                    "messages": f"{label} người dùng thành công!",
                }

    return {
        "error": 1,
        "messages": f"Facebook không xác nhận thao tác {label.lower()} người dùng.",
    }


def _is_confirmed_node(value: Any) -> bool:  # Loại kết quả lỗi hoặc chỉ có metadata.
    if not isinstance(value, dict) or not value:
        return False
    for field in ("success", "status"):
        if field in value and not _is_success_value(value[field]):
            return False
    for field in ("error", "error_message"):
        if field in value and _is_nonempty(value[field]):
            return False
    return any(
        field not in {"__typename", "client_mutation_id", "error", "error_message"}
        and _is_nonempty(field_value)
        for field, field_value in value.items()
    )


def _is_nonempty(value: Any) -> bool:  # Loại giá trị rỗng, số 0 và False.
    if value is None or value is False:
        return False
    if isinstance(value, (dict, list, tuple, set, str)):
        return bool(value)
    return value != 0


def _is_success_value(value: Any) -> bool:  # Loại các trạng thái báo thất bại.
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value.strip().casefold() not in {
            "",
            "0",
            "error",
            "failed",
            "failure",
            "false",
        }
    return value != 0


async def func(
    dataFB: dict[str, Any],
    idUser: str | int,
    choiceInteract: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:  # Chặn hoặc bỏ chặn một người dùng.
    try:
        data_form, choice = _build_request(dataFB, idUser, choiceInteract)
        payload = await post_form_json_async(
            GRAPHQL_URL,
            data_form,
            dataFB["cookieFacebook"],
            client=client,
        )
        return _parse_response(payload, choice)
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        return {"error": 1, "messages": str(exc)}
