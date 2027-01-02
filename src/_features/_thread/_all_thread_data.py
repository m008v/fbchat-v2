"""
Đường dẫn file:
  src/_features/_thread/_all_thread_data.py

Mục đích:
  - Lấy thông tin và danh sách các đoạn chat/thread.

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

import asyncio
import json
import re
import time
from collections.abc import Iterator
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

import httpx

from _core._utils import (
    formAll,
    mainRequests,
    send_request,
    send_request_async,
)

GRAPHQLBATCH_RETRIES = 2
_URL = "https://www.facebook.com/api/graphqlbatch/"


def _parse_graphqlbatch_response(
    text: str,
) -> dict[str, Any]:  # Đọc kết quả o0 và loại cả lô nếu có lỗi.
    """Đọc chuỗi nhiều JSON object mà GraphQL batch trả về."""
    if not isinstance(text, str):
        raise ValueError("Phản hồi GraphQL batch không hợp lệ.")
    payload = text.strip()
    if payload.startswith("for (;;);"):
        payload = payload[len("for (;;);") :].lstrip()

    decoder = json.JSONDecoder()
    index = 0
    batch = None
    while index < len(payload):
        while index < len(payload) and payload[index].isspace():
            index += 1
        if index >= len(payload):
            break
        item, index = decoder.raw_decode(payload, index)
        if not isinstance(item, dict):
            continue
        # Chỉ gửi một truy vấn. Lỗi ở bất kỳ phần nào, kể cả dòng tổng kết,
        # khiến cả batch không dùng được cho đồng bộ MQTT.
        if (
            item.get("error")
            or item.get("errors")
            or item.get("error_results") not in (None, 0, "0")
            or item.get("successful_results") in (0, "0")
        ):
            raise ValueError("Facebook báo lỗi trong GraphQL batch.")
        if "o0" in item:
            result = item["o0"]
            if (
                not isinstance(result, dict)
                or result.get("error")
                or result.get("errors")
            ):
                raise ValueError("Truy vấn o0 trong GraphQL batch thất bại.")
            batch = item
    if batch is None:
        raise ValueError("Không tìm thấy object o0 trong phản hồi GraphQL batch.")
    return batch


def _message_threads(batch: dict[str, Any]) -> dict[str, Any]:  # Lấy dữ liệu hội thoại.
    data = batch["o0"].get("data")
    viewer = data.get("viewer") if isinstance(data, dict) else None
    threads = viewer.get("message_threads") if isinstance(viewer, dict) else None
    if not isinstance(threads, dict):
        raise ValueError("GraphQL batch thiếu dữ liệu message_threads.")
    return threads


def _read_sequence(message_threads: dict[str, Any]) -> int:  # Đọc mốc đồng bộ không âm.
    try:
        seq_id = int(str(message_threads.get("sync_sequence_id")).strip())
    except (TypeError, ValueError):
        seq_id = -1
    if seq_id < 0:
        raise ValueError("sync_sequence_id không hợp lệ.")
    return seq_id


def _iter_threads(
    nodes: object,
) -> Iterator[tuple[str, dict[str, Any]]]:  # Duyệt các cuộc trò chuyện có ID hợp lệ.
    if not isinstance(nodes, list):
        return
    for thread in nodes:
        if not isinstance(thread, dict):
            continue
        key = thread.get("thread_key")
        thread_id = key.get("thread_fbid") if isinstance(key, dict) else None
        if isinstance(thread_id, bool) or not isinstance(thread_id, (str, int)):
            continue
        if str(thread_id).strip():
            yield str(thread_id), thread


def _string_or_none(value: object) -> str | None:  # Chỉ giữ giá trị kiểu chuỗi.
    return value if isinstance(value, str) else None


def _thread_list(nodes: object) -> dict[str, Any]:  # Giữ ID và tên nhóm cùng thứ tự.
    thread_ids: list[str] = []
    thread_names: list[str | None] = []
    for thread_id, thread in _iter_threads(nodes):
        thread_ids.append(thread_id)
        thread_names.append(_string_or_none(thread.get("name")))
    return {
        "threadIDList": thread_ids,
        "threadNameList": thread_names,
        "countThread": len(thread_ids),
    }


def _build_form(dataFB: dict[str, Any]) -> dict[str, Any]:  # Lấy tối đa 50 hội thoại.
    data_form = formAll(dataFB, requireGraphql=False)
    data_form["queries"] = json.dumps(
        {
            "o0": {
                "doc_id": "3336396659757871",
                "query_params": {
                    "limit": 50,
                    "before": None,
                    "tags": ["INBOX"],
                    "includeDeliveryReceipts": False,
                    "includeSeqID": True,
                },
            }
        },
        separators=(",", ":"),
    )
    return data_form


def _request_args(dataFB: dict[str, Any]) -> dict[str, Any]:  # Tạo yêu cầu chỉ đọc.
    args = mainRequests(_URL, _build_form(dataFB), dataFB["cookieFacebook"])
    args["_read_only"] = True  # GraphQL batch này chỉ đọc danh sách thread.
    return args


def _post_graphqlbatch(
    dataFB: dict[str, Any], client: httpx.Client | None = None
) -> httpx.Response:  # Đọc hộp thư đồng bộ, thử lại khi lỗi mạng.
    last_error: httpx.HTTPError | None = None
    for attempt in range(GRAPHQLBATCH_RETRIES + 1):
        try:
            response = send_request(_request_args(dataFB), client=client)
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            last_error = error
            if attempt == GRAPHQLBATCH_RETRIES:
                raise
    assert last_error is not None
    raise last_error


async def _post_graphqlbatch_async(
    dataFB: dict[str, Any], client: httpx.AsyncClient | None = None
) -> httpx.Response:  # Đọc hộp thư bất đồng bộ, thử lại khi lỗi mạng.
    last_error: httpx.HTTPError | None = None
    for attempt in range(GRAPHQLBATCH_RETRIES + 1):
        try:
            response = await send_request_async(_request_args(dataFB), client=client)
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            last_error = error
            if attempt == GRAPHQLBATCH_RETRIES:
                raise
            await asyncio.sleep(0)
    assert last_error is not None
    raise last_error


def _build_result(
    response: httpx.Response, elapsed: float
) -> dict[str, Any]:  # Gộp hội thoại, mốc đồng bộ và thời gian tải.
    parsed_batch = _parse_graphqlbatch_response(response.text)
    message_threads = _message_threads(parsed_batch)
    last_seq_id = _read_sequence(message_threads)
    return {
        "dataGet": json.dumps(parsed_batch, ensure_ascii=False),
        "ProcessingTime": elapsed,
        "last_seq_id": last_seq_id,
        "dataAllThread": _thread_list(message_threads.get("nodes")),
    }


def func_blocking(
    dataFB: dict[str, Any], *, client: httpx.Client | None = None
) -> dict[str, Any]:  # Tải hộp thư trên luồng hiện tại.
    """Blocking entrypoint dùng chung request builder và response parser."""
    started = time.perf_counter()
    response = _post_graphqlbatch(dataFB, client)
    return _build_result(response, time.perf_counter() - started)


async def func(
    dataFB: dict[str, Any], *, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:  # Tải danh sách hội thoại và mốc đồng bộ.
    started = time.perf_counter()
    response = await _post_graphqlbatch_async(dataFB, client)
    return _build_result(response, time.perf_counter() - started)


def _as_dict(value: object) -> dict[str, Any]:  # Dùng dict rỗng nếu giá trị sai kiểu.
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:  # Dùng danh sách rỗng nếu giá trị sai kiểu.
    return value if isinstance(value, list) else []


def _avatar_url(value: object) -> str | None:  # Lọc URL ảnh lỗi, giữ nguyên chữ ký CDN.
    """Kiểm tra cú pháp, giữ nguyên URL và chữ ký của CDN khi xuất."""
    if not isinstance(value, str) or not value.isprintable():
        return None
    # urlsplit có thể bỏ khoảng trắng hoặc ký tự điều khiển trước khi tách.
    if re.search(r'[ "<>\\^`{|}]|%(?![0-9a-fA-F]{2})', value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname
        if (
            url.scheme not in {"http", "https"}
            or not host
            or url.username is not None
            or url.netloc.endswith(":")
            or url.port == 0
            or "%" in host
            or "#" in url.fragment
            or any(ch in url.path or ch in url.fragment for ch in "[]")
        ):
            return None
        # Một số bản Python bỏ qua phần thừa quanh [host] khi đọc hostname.
        if ("[" in url.netloc or "]" in url.netloc) and not re.fullmatch(
            r"\[[^\[\]]+\](?::[0-9]+)?", url.netloc
        ):
            return None
        if ":" in host or re.fullmatch(r"[0-9.]+", host):
            ip_address(host)
        else:
            domain = host.encode("idna").decode("ascii").removesuffix(".")
            if len(domain) > 253 or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in domain.split(".")
            ):
                return None
    except ValueError:
        return None
    return value


def _record_id(record: object) -> str | None:  # Lấy ID bản ghi ở dạng chuỗi không rỗng.
    value = _as_dict(record).get("id")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    identifier = str(value)
    return identifier if identifier.strip() else None


def _features_blocking(
    dataGet: str, threadID: str | int, commandUse: str
) -> Any:  # Tra thông tin nhóm và thành viên từ dữ liệu đã tải.
    try:
        batch = _parse_graphqlbatch_response(dataGet)
        nodes = _message_threads(batch)["nodes"]
    except (KeyError, TypeError, ValueError):
        try:
            return json.loads(dataGet)["o0"]["errors"][0]["summary"]
        except (KeyError, TypeError, IndexError, json.JSONDecodeError):
            return "Không thể xử lý dữ liệu danh sách cuộc trò chuyện."

    data_thread = next(
        (
            thread
            for thread_id, thread in _iter_threads(nodes)
            if thread_id == str(threadID)
        ),
        None,
    )
    if data_thread is None:
        return "Không tìm thấy cuộc trò chuyện trong danh sách đã tải."

    admins = _as_list(data_thread.get("thread_admins"))
    if commandUse == "getAdmin":
        return {
            "adminThreadList": [
                admin_id for admin in admins if (admin_id := _record_id(admin))
            ]
        }

    participants = _as_dict(data_thread.get("all_participants"))
    edges = _as_list(participants.get("edges"))
    if commandUse == "threadInfomation":
        customization = _as_dict(data_thread.get("customization_info"))
        joinable = _as_dict(data_thread.get("joinable_mode"))
        return {
            "nameThread": _string_or_none(data_thread.get("name")),
            "IDThread": threadID,
            "emojiThread": customization.get("emoji"),
            "messageCount": data_thread.get("messages_count", 0),
            "adminThreadCount": len(admins),
            "memberCount": len(edges),
            "approvalMode": "Bật" if data_thread.get("approval_mode") else "Tắt",
            "joinableMode": "Bật" if str(joinable.get("mode")) != "0" else "Tắt",
            "urlJoinableThread": joinable.get("link"),
        }
    if commandUse == "exportMemberListToJson":
        members: list[str] = []
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            node = _as_dict(edge.get("node"))
            actor = _as_dict(node.get("messaging_actor"))
            actor_id = _record_id(actor)
            if actor_id is None:
                continue
            image = _as_dict(actor.get("big_image_src"))
            members.append(
                json.dumps(
                    {
                        actor_id: {
                            "nameFB": _string_or_none(actor.get("name")),
                            "idFacebook": actor_id,
                            "profileUrl": actor.get("url"),
                            "avatarUrl": _avatar_url(image.get("uri")),
                            "gender": actor.get("gender"),
                            "usernameFB": actor.get("username"),
                        }
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return members
    return {"error": f"Lệnh không được hỗ trợ: {commandUse}"}


async def features(
    dataGet: str, threadID: str | int, commandUse: str
) -> Any:  # Đọc dữ liệu nhóm trong bộ nhớ theo lệnh.
    """API đồng nhất cho workflow async; bước này chỉ xử lý dữ liệu trong bộ nhớ."""
    return _features_blocking(dataGet, threadID, commandUse)
