"""
Đường dẫn file:
  src/_features/_facebook/_professional.py

Mục đích:
  - Bật/tắt chế độ chuyên nghiệp (Professional Mode).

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
from _features._facebook._mutation import mutation_node

GRAPHQL_URL = "https://www.facebook.com/api/graphql/"


def _normalize_status(value: bool | str | None) -> bool:  # Đổi bật hoặc tắt sang bool.
    if isinstance(value, bool):
        return value
    normalized = str(value or "").strip().casefold()
    if normalized in {"on", "bật", "true", "1"}:
        return True
    if normalized in {"off", "tắt", "false", "0"}:
        return False
    raise ValueError("statusBusiness chỉ nhận on/off, bật/tắt hoặc bool.")


def _build_request(
    dataFB: dict[str, Any], enabled: bool
) -> dict[str, Any]:  # Chọn truy vấn đổi chế độ chuyên nghiệp.
    if enabled:
        doc_id = "6580386111988379"
        friendly_name = "CometProfilePlusOnboardingDialogTransitionMutation"
        variables = {"category_id": random.randrange(1738263827237839), "surface": None}
    else:
        doc_id = "4947853815250139"
        friendly_name = "CometProfilePlusRollbackMutation"
        variables = {}
    data_form = formAll(dataFB, friendly_name, doc_id)
    data_form["variables"] = json.dumps(variables, separators=(",", ":"))
    return data_form


def _parse_response(
    payload: dict[str, Any], enabled: bool
) -> dict[str, Any]:  # Kiểm tra xác nhận đổi chế độ hồ sơ.
    name = (
        "profile_plus_onboarding_dialog_transition"
        if enabled
        else "profile_plus_rollback"
    )
    node, message = mutation_node(payload, name)
    if node.get("success") is not True:
        return {
            "error": 1,
            "messages": message
            or "Facebook không xác nhận thay đổi chế độ chuyên nghiệp.",
        }
    action = "Bật" if enabled else "Tắt"
    return {
        "success": 1,
        "messages": f"{action} trang cá nhân chuyên nghiệp thành công!",
    }


async def func(
    dataFB: dict[str, Any],
    statusBusiness: bool | str | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:  # Bật hoặc tắt chế độ chuyên nghiệp.
    try:
        enabled = _normalize_status(statusBusiness)
        payload = await post_form_json_async(
            GRAPHQL_URL,
            _build_request(dataFB, enabled),
            dataFB["cookieFacebook"],
            client=client,
        )
        return _parse_response(payload, enabled)
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        return {"error": 1, "messages": str(exc)}
