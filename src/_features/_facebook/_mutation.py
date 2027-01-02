"""Kiểm tra lỗi GraphQL trước khi đọc xác nhận riêng của từng mutation."""

from typing import Any


def _error_message(value: dict[str, Any]) -> str | None:  # Lấy lỗi GraphQL nếu có.
    errors = value.get("errors")
    if errors is not None and errors != []:
        first = errors[0] if isinstance(errors, list) else errors
        message = first.get("message") if isinstance(first, dict) else None
        if isinstance(message, str) and message.strip():
            return message
        return "Facebook không phản hồi hợp lệ."

    message = value.get("error_message")
    if isinstance(message, str) and message.strip():
        return message
    if value.get("error") or message:
        return "Facebook không phản hồi hợp lệ."
    return None


def _has_failure_flag(value: dict[str, Any]) -> bool:  # Phát hiện cờ thất bại.
    # Chỉ chặn cờ thất bại tường minh ở lớp ngoài. Từng mutation tự xác nhận.
    for field in ("success", "status"):
        flag = value.get(field)
        if flag is False or flag == 0:
            return True
        if isinstance(flag, str) and flag.strip().casefold() in {
            "0",
            "error",
            "failed",
            "failure",
            "false",
        }:
            return True
    return False


def mutation_node(
    payload: dict[str, Any], name: str
) -> tuple[dict[str, Any], str | None]:  # Lấy kết quả khi các trạng thái nhất quán.
    """Trả node rỗng khi có lỗi, thiếu dữ liệu hoặc trạng thái mâu thuẫn."""
    message = _error_message(payload)
    if message:
        return {}, message
    data = payload.get("data")
    if not isinstance(data, dict):
        return {}, None
    message = _error_message(data)
    if message:
        return {}, message
    node = data.get(name)
    if not isinstance(node, dict):
        return {}, None

    message = _error_message(node)
    if message or _has_failure_flag(payload) or _has_failure_flag(data):
        return {}, message
    if "success" in node and node["success"] is not True:
        return {}, None
    status = node.get("status", True)
    if status is not True and not (
        isinstance(status, str) and status.strip().casefold() == "success"
    ):
        return {}, None
    return node, None


def has_id(value: object) -> bool:  # Chấp nhận chuỗi không rỗng hoặc số nguyên dương.
    if isinstance(value, str):
        return bool(value.strip())
    return type(value) is int and value > 0
