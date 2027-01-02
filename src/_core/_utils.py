"""
Đường dẫn file:
  src/_core/_utils.py

Mục đích:
  - Chứa các tiện ích dùng chung như build form GraphQL, parse JSON, escape string.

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
import os
import random
import re
import string
import time
from io import BufferedReader
from itertools import count
from mimetypes import guess_type
from typing import Any, Generator

import httpx

from _core._http import get_async, get_blocking, post_async, post_blocking

# User-Agent pool — xoay ngẫu nhiên để giảm fingerprint detection từ Facebook
_USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
]
_SEC_CH_UA = '"Chromium";v="137", "Not;A=Brand";v="24", "Google Chrome";v="137"'
_REQUEST_COUNTER = count(1)


def Headers(
    dataForm: dict[str, Any] | str | None = None, Host: str = "www.facebook.com"
) -> dict[str, str]:  # Tạo header HTTP theo tên máy chủ.
    headers: dict[str, str] = {}
    headers["Host"] = Host
    headers["Connection"] = "keep-alive"
    headers["User-Agent"] = random.choice(_USER_AGENTS)
    headers["Accept"] = "*/*"
    headers["Origin"] = "https://" + Host
    headers["Sec-Fetch-Site"] = "same-origin"
    headers["Sec-Fetch-Mode"] = "cors"
    headers["Sec-Fetch-Dest"] = "empty"
    headers["Referer"] = "https://" + Host
    headers["sec-ch-ua"] = _SEC_CH_UA
    headers["sec-ch-ua-mobile"] = "?0"
    headers["sec-ch-ua-platform"] = '"Windows"'
    headers["Accept-Language"] = "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7"
    return headers


def digitToChar(digit: int) -> str:  # Dùng chữ cái cho các giá trị từ 10 trở lên.
    if digit < 10:
        return str(digit)
    return chr(ord("a") + digit - 10)


def str_base(number: int, base: int) -> str:  # Biểu diễn số nguyên theo cơ số đã chọn.
    if number < 0:
        return "-" + str_base(-number, base)
    d, m = divmod(number, base)
    if d > 0:
        return str_base(d, base) + digitToChar(m)
    return digitToChar(m)


def parse_cookie_string(
    cookie_str: str,
) -> dict[str, str]:  # Tách từng cặp tên và giá trị của cookie.
    out: dict[str, str] = {}
    for part in cookie_str.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        out[k.strip()] = v.strip()
    return out


def dataSplit(
    string1: str,
    string2: str,
    numberSplit1: int | None = None,
    numberSplit2: int | None = None,
    HTML: str | None = None,
    amount: int | None = None,
    string3: str | None = None,
    numberSplit3: int | None = None,
    defaultValue: bool | None = None,
) -> str | None:  # Trích chuỗi từ HTML theo các dấu phân cách.
    if HTML is None:
        raise ValueError("HTML không được để trống.")
    if defaultValue:
        numberSplit1, numberSplit2 = 1, 0
    if numberSplit1 is None or numberSplit2 is None:
        raise ValueError("Thiếu chỉ số tách chuỗi.")
    if amount is None:
        return HTML.split(string1)[numberSplit1].split(string2)[numberSplit2]
    if amount == 3:
        if string3 is None or numberSplit3 is None:
            raise ValueError("Thiếu tham số cho lần tách chuỗi thứ ba.")
        return (
            HTML.split(string1)[numberSplit1]
            .split(string2)[numberSplit2]
            .split(string3)[numberSplit3]
        )
    raise ValueError(f"Số lần tách không được hỗ trợ: {amount}")


def formAll(
    dataFB: dict[str, Any],
    FBApiReqFriendlyName: str | None = None,
    docID: str | int | None = None,
    requireGraphql: bool = True,
) -> dict[str, Any]:  # Tạo biểu mẫu kèm token và tùy chọn GraphQL.
    dataForm: dict[str, Any] = {
        "fb_dtsg": dataFB["fb_dtsg"],
        "jazoest": dataFB["jazoest"],
        "__a": 1,
        "__user": str(dataFB["FacebookID"]),
        "__req": str_base(next(_REQUEST_COUNTER), 36),
        "__rev": dataFB["clientRevision"],
        "av": dataFB["FacebookID"],
    }

    if requireGraphql:
        dataForm["fb_api_caller_class"] = "RelayModern"
        dataForm["fb_api_req_friendly_name"] = FBApiReqFriendlyName
        dataForm["server_timestamps"] = "true"
        dataForm["doc_id"] = str(docID)

    return dataForm


def clearHTML(text: str) -> str:  # Loại bỏ thẻ HTML khỏi văn bản.
    regex = re.compile(r"<[^>]+>")
    return regex.sub("", text)


def mainRequests(
    urlRequests: str, dataForm: dict[str, Any], setCookies: str
) -> dict[str, Any]:  # Ghép URL, biểu mẫu, header và cookie.
    return {
        "headers": Headers(dataForm, "www.facebook.com"),
        "url": urlRequests,
        "data": dataForm,
        "cookies": parse_cookie_string(setCookies),
        "verify": True,
    }


def send_request(
    req_kwargs: dict[str, Any],
    *,
    client: httpx.Client | None = None,
) -> httpx.Response:  # Gửi POST qua client HTTP đồng bộ.
    return post_blocking(req_kwargs, client=client)


async def send_request_async(
    req_kwargs: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> httpx.Response:  # Gửi POST qua client HTTP bất đồng bộ.
    return await post_async(req_kwargs, client=client)


def send_get_request(
    req_kwargs: dict[str, Any],
    *,
    client: httpx.Client | None = None,
) -> httpx.Response:  # Gửi GET qua client HTTP đồng bộ.
    return get_blocking(req_kwargs, client=client)


async def send_get_request_async(
    req_kwargs: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
) -> httpx.Response:  # Gửi GET qua client HTTP bất đồng bộ.
    return await get_async(req_kwargs, client=client)


def parse_json_response(
    text: str, *, strip_for_loop_prefix: bool = False
) -> dict[str, Any]:  # Đọc JSON dạng đối tượng từ phản hồi Facebook.
    """Giải mã JSON Facebook và xử lý tiền tố chống JSON hijacking nếu có."""
    payload = (text or "").strip()
    if strip_for_loop_prefix and payload.startswith("for (;;);"):
        payload = payload[len("for (;;);") :].lstrip()
    parsed = json.loads(payload)
    if not isinstance(parsed, dict):
        raise ValueError("Facebook trả về JSON không phải object.")
    return parsed


def messaging_failure(
    response: dict[str, Any],
) -> dict[str, Any] | None:  # Tìm lỗi API nhắn tin ở gốc hoặc trong payload.
    """Tìm lỗi tường minh của API /messaging/ ở gốc hoặc trong payload."""
    failure = None
    for item in (response, response.get("payload")):
        if not isinstance(item, dict):
            continue
        # Ưu tiên mã lỗi cụ thể kể cả khi cấp ngoài chỉ báo success=false.
        if item.get("error"):
            return item
        if item.get("errors") or item.get("success") is False:
            failure = item
    return failure


def post_form_json(
    url: str,
    data_form: dict[str, Any],
    cookies: str,
    *,
    strip_for_loop_prefix: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:  # Gửi biểu mẫu đồng bộ và đọc JSON trả về.
    response = send_request(mainRequests(url, data_form, cookies), client=client)
    response.raise_for_status()
    return parse_json_response(
        response.text, strip_for_loop_prefix=strip_for_loop_prefix
    )


async def post_form_json_async(
    url: str,
    data_form: dict[str, Any],
    cookies: str,
    *,
    strip_for_loop_prefix: bool = False,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:  # Gửi biểu mẫu bất đồng bộ và đọc JSON trả về.
    response = await send_request_async(
        mainRequests(url, data_form, cookies),
        client=client,
    )
    response.raise_for_status()
    return parse_json_response(
        response.text, strip_for_loop_prefix=strip_for_loop_prefix
    )


def generate_session_id() -> int:  # Tạo ID phiên dạng số ngẫu nhiên.
    """Generate a random session ID between 1 and 9007199254740991."""
    return random.randint(1, 2**53)


def generate_client_id() -> str:  # Ghép năm nhóm ký tự thành ID client.

    def gen(length: int) -> str:  # Tạo một nhóm chữ thường và chữ số ngẫu nhiên.
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))

    return gen(8) + "-" + gen(4) + "-" + gen(4) + "-" + gen(4) + "-" + gen(12)


def json_minimal(data: Any) -> str:  # Xuất JSON không có khoảng trắng thừa.
    """Get JSON data in minimal form."""
    return json.dumps(data, separators=(",", ":"))


def _set_chat_on(value: Any) -> str:  # Chuyển trạng thái chat thành JSON gọn.

    return json_minimal(value)


def gen_threading_id() -> str:  # Ghép thời điểm và 22 bit ngẫu nhiên thành ID.

    return str(
        int(
            format(int(time.time() * 1000), "b")
            + (
                "0000000000000000000000"
                + format(int(random.random() * 4294967295), "b")
            )[-22:],
            2,
        )
    )


def require_list(list_: list[Any] | Any) -> set[Any]:  # Gom đầu vào thành tập hợp.
    if isinstance(list_, list):
        return set(list_)
    else:
        return set([list_])


def get_files_from_paths(
    filenames: str | list[str],
) -> Generator[
    tuple[str, BufferedReader, str | None], None, None
]:  # Mở lần lượt từng tệp kèm tên và loại MIME.
    if isinstance(filenames, str):
        filenames = [filenames]
    for filename in filenames:
        with open(filename, "rb") as file_handle:
            yield (
                os.path.basename(filename),
                file_handle,
                guess_type(filename)[0],
            )


def formatResults(type: str, text: str) -> dict[str, str]:  # Gói thông báo kết quả.
    return {"status": type, "message": text}


def randStr(length: int) -> str:  # Tạo chuỗi chữ thường và chữ số ngẫu nhiên.
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))
