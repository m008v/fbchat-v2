"""HTTP and response handling shared by Messenger theme and note operations."""

from __future__ import annotations

import asyncio
import ssl
import time
from typing import Any

import httpx

from _core._http import current_account_transport, resolve_account_proxy
from _core._utils import (
    formAll,
    json_minimal,
    mainRequests,
    parse_json_response,
    send_request,
    send_request_async,
)

_URL = "https://www.facebook.com/api/graphql/"
GRAPHQL_TIMEOUT = 45
_RETRY_DELAYS = (0.25, 0.5)
GRAPHQL_RETRIES = len(_RETRY_DELAYS)
_SESSION_FIELDS = {
    "access_token",
    "authorization",
    "cookie",
    "cookiefacebook",
    "cookies",
    "fb_dtsg",
    "fb_dtsg_ag",
    "jazoest",
    "lsd",
    "password",
    "set-cookie",
    "xs",
}


def _build_request(
    data_fb: dict[str, Any],
    friendly_name: str,
    doc_id: int,
    variables: dict[str, Any],
    proxy: str | None,
) -> dict[str, Any]:  # Chuẩn bị biến, phiên và proxy cho GraphQL.
    form = formAll(data_fb, friendly_name, doc_id)
    form["variables"] = json_minimal(variables)
    request = mainRequests(_URL, form, data_fb["cookieFacebook"])
    request["timeout"] = GRAPHQL_TIMEOUT
    effective_proxy = resolve_account_proxy(proxy)
    if effective_proxy is not None and current_account_transport() is None:
        request["proxy"] = effective_proxy
    return request


def _request_error(
    message: str, exception: str | None, friendly_name: str, doc_id: int
) -> dict[str, Any]:  # Gắn tên truy vấn và doc_id vào lỗi.
    error = {"message": message, "friendly_name": friendly_name, "doc_id": str(doc_id)}
    if exception is not None:
        error["exception"] = exception
    return {"errors": [error]}


def _diagnostic(value: Any, depth: int = 0) -> Any:  # Che dữ liệu phiên khi duyệt lỗi.
    """Copy error data without echoing session fields or walking unbounded trees."""
    if depth >= 16:
        return "<truncated>"
    if isinstance(value, dict):
        return {
            key: (
                "<redacted>"
                if key.casefold() in _SESSION_FIELDS
                else _diagnostic(item, depth + 1)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_diagnostic(item, depth + 1) for item in value]
    return value


def invalid_response(
    message: str, response: dict[str, Any]
) -> dict[str, Any]:  # Báo phản hồi sai kèm dữ liệu đã lọc.
    return {"error": 1, "messages": message, "raw": _diagnostic(response)}


def graphql_error(
    response: dict[str, Any],
) -> dict[str, Any] | None:  # Ưu tiên lỗi GraphQL kể cả khi có dữ liệu.
    """Ưu tiên lỗi ngay cả khi Facebook trả về cả dữ liệu và lỗi."""
    errors = response.get("errors")
    error = response.get("error")
    if errors is not None and errors != []:
        first = errors[0] if isinstance(errors, list) else errors
        details = first if isinstance(first, dict) else {}
    elif error or response.get("success") is False:
        details = error if isinstance(error, dict) else {}
        if isinstance(error, (int, str)) and not isinstance(error, bool):
            details = {"code": error}
    else:
        return None

    for message in (
        details.get("message"),
        response.get("errorDescription"),
        response.get("errorSummary"),
        response.get("message"),
    ):
        if isinstance(message, str) and message.strip():
            break
    else:
        message = "Facebook trả về lỗi GraphQL không hợp lệ."
    return {"error": 1, "messages": message, "details": _diagnostic(details)}


def _parse_response(
    response: httpx.Response, friendly_name: str, doc_id: int
) -> dict[str, Any]:  # Kiểm tra HTTP và đọc JSON của GraphQL.
    response.raise_for_status()
    try:
        return parse_json_response(response.text, strip_for_loop_prefix=True)
    except (ValueError, RecursionError):
        # The body can contain a login page or private session data.
        return _request_error("Invalid JSON response", None, friendly_name, doc_id)


def _retry_delay(
    exc: httpx.HTTPError, attempt: int, retries: int
) -> float | None:  # Tính thời gian chờ nếu có thể thử lại.
    if attempt >= min(retries, GRAPHQL_RETRIES):
        return None
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code not in {408, 500, 502, 503, 504}:
            return None
        if "Retry-After" in exc.response.headers:
            return None
    elif not isinstance(
        exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
    ):
        return None
    elif isinstance(exc, httpx.ConnectError):
        # HTTPX and httpcore both wrap permanent certificate failures.
        cause = exc.__cause__
        seen: set[int] = set()
        while cause is not None and id(cause) not in seen:
            if isinstance(cause, ssl.SSLCertVerificationError):
                return None
            seen.add(id(cause))
            cause = cause.__cause__
    return _RETRY_DELAYS[attempt]


def _http_error(
    exc: httpx.HTTPError, friendly_name: str, doc_id: int
) -> dict[str, Any]:  # Báo lỗi HTTP mà không lộ nội dung ngoại lệ.
    message = "Facebook GraphQL request failed."
    if isinstance(exc, httpx.TimeoutException):
        message = f"Facebook GraphQL request timed out after {GRAPHQL_TIMEOUT} seconds."
    elif isinstance(exc, httpx.HTTPStatusError):
        message = f"Facebook GraphQL request failed (HTTP {exc.response.status_code})."
    # HTTPX exception text can include credentials or headers.
    return _request_error(message, type(exc).__name__, friendly_name, doc_id)


def post_graphql_blocking(
    data_fb: dict[str, Any],
    friendly_name: str,
    doc_id: int,
    variables: dict[str, Any],
    *,
    retries: int = 0,
    proxy: str | None = None,
) -> dict[str, Any]:  # Gửi GraphQL đồng bộ, giới hạn số lần thử.
    request = _build_request(data_fb, friendly_name, doc_id, variables, proxy)
    attempt = 0
    while True:
        try:
            return _parse_response(send_request(request), friendly_name, doc_id)
        except httpx.HTTPError as exc:
            delay = _retry_delay(exc, attempt, retries)
            if delay is None:
                return _http_error(exc, friendly_name, doc_id)
            time.sleep(delay)
            attempt += 1


async def post_graphql(
    data_fb: dict[str, Any],
    friendly_name: str,
    doc_id: int,
    variables: dict[str, Any],
    *,
    retries: int = 0,
    proxy: str | None = None,
) -> dict[str, Any]:  # Gửi GraphQL bất đồng bộ, mặc định một lần.
    """Send once by default. Only read-only operations may opt into retries."""
    request = _build_request(data_fb, friendly_name, doc_id, variables, proxy)
    attempt = 0
    while True:
        try:
            response = await send_request_async(request)
            return _parse_response(response, friendly_name, doc_id)
        except httpx.HTTPError as exc:
            delay = _retry_delay(exc, attempt, retries)
            if delay is None:
                return _http_error(exc, friendly_name, doc_id)
            await asyncio.sleep(delay)
            attempt += 1
