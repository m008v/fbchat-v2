"""Giới hạn gửi và phản hồi lỗi xác thực/rate limit trong một tài khoản."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Literal

import httpx

_Reasons = Literal[
    "auth_required",
    "rate_limited",
    "local_rate_limited",
    "session_token_expired",
    "session_refresh_failed",
    "account_closed",
]
_MESSAGES: dict[_Reasons, str] = {
    "auth_required": "Phiên cần xác thực lại trước khi tiếp tục.",
    "rate_limited": "Facebook đang giới hạn lưu lượng của tài khoản.",
    "local_rate_limited": "Đã hết lượt gửi của hội thoại hoặc tài khoản.",
    "session_token_expired": "Token phiên đã hết hạn. Lệnh vừa gọi cần được xem lại.",
    "session_refresh_failed": "Chưa thể làm mới token phiên.",
    "account_closed": "Transport của tài khoản đã đóng.",
}


class TransportError(RuntimeError):
    """Lỗi điều phối đã lọc dữ liệu nhạy cảm, có mã lý do cho caller."""

    def __init__(
        self,
        reason: _Reasons,
        *,
        retry_after: float | None = None,
        session_refreshed: bool = False,
    ) -> None:  # Ghi lý do lỗi, thời gian chờ và trạng thái phiên.
        super().__init__(_MESSAGES[reason])
        self.reason = reason
        self.retry_after = retry_after
        self.session_refreshed = session_refreshed


@dataclass(frozen=True)
class SendRateLimit:
    """Số lệnh gửi mỗi giây và kích thước burst cho từng scope."""

    per_thread_rate: float = 1.0
    per_thread_burst: int = 3
    account_rate: float = 5.0
    account_burst: int = 10
    max_threads: int = 1024

    def __post_init__(self) -> None:  # Kiểm tra tốc độ và hạn mức gửi.
        for rate in (self.per_thread_rate, self.account_rate):
            if not math.isfinite(rate) or rate <= 0:
                raise ValueError("Tốc độ gửi phải là số dương hữu hạn.")
        for size in (self.per_thread_burst, self.account_burst, self.max_threads):
            if type(size) is not int or size < 1:
                raise ValueError(
                    "Kích thước burst và số hội thoại phải là số nguyên dương."
                )


@dataclass
class _Bucket:
    tokens: float
    updated: float

    def available(
        self, now: float, rate: float, burst: int
    ) -> float:  # Tính số lượt gửi còn lại.
        return min(burst, self.tokens + max(0.0, now - self.updated) * rate)


class _AccountTraffic:
    def __init__(self, limit: SendRateLimit) -> None:  # Đặt hạn mức gửi của tài khoản.
        self._limit = limit
        self._lock = threading.Lock()
        self._account = _Bucket(limit.account_burst, time.monotonic())
        self._threads: dict[str, _Bucket] = {}
        self._until = 0.0
        self._auth_required = False
        self._closed = False

    def close(self) -> None:  # Chặn yêu cầu mới và xóa hạn mức hội thoại.
        with self._lock:
            self._closed = True
            self._threads.clear()

    def require_auth(self) -> None:  # Đánh dấu tài khoản cần xác thực lại.
        with self._lock:
            self._auth_required = True

    def cool_down(self, seconds: float) -> None:  # Tạm ngừng gửi, sau đó cấp một lượt.
        with self._lock:
            self._until = max(self._until, time.monotonic() + seconds)
            # Khi hết cooldown, mở lại với một lượt gửi thay vì cả burst.
            self._account = _Bucket(1, self._until)

    def admit(
        self,
        thread_ids: Iterable[str] | None = None,
        *,
        allow_during_cooldown: bool = False,
    ) -> None:  # Kiểm tra trạng thái trước khi trừ lượt gửi.
        """Bảo vệ request mới. Chỉ trừ token nếu đây là lệnh gửi."""
        with self._lock:
            now = time.monotonic()
            if self._closed:
                raise TransportError("account_closed")
            if self._auth_required:
                raise TransportError("auth_required")
            if now < self._until and not allow_during_cooldown:
                raise TransportError("rate_limited", retry_after=self._until - now)
            if thread_ids is not None:
                self._spend(now, set(thread_ids))

    def _spend(self, now: float, thread_ids: set[str]) -> None:  # Trừ lượt gửi đã dùng.
        limit = self._limit
        available = self._account.available(
            now, limit.account_rate, limit.account_burst
        )
        cost = max(1, len(thread_ids))
        if cost > limit.account_burst:
            raise ValueError("Số hội thoại vượt kích thước burst của tài khoản.")
        if available < cost:
            raise TransportError(
                "local_rate_limited",
                retry_after=(cost - available) / limit.account_rate,
            )
        if len(thread_ids) > limit.max_threads:
            raise ValueError("Một lệnh gửi có quá nhiều hội thoại.")
        if len(self._threads.keys() | thread_ids) > limit.max_threads:
            # Chỉ dọn bucket đã đầy để không cấp lại token sớm cho hội thoại cũ.
            self._threads = {
                key: bucket
                for key, bucket in self._threads.items()
                if key in thread_ids
                or bucket.available(now, limit.per_thread_rate, limit.per_thread_burst)
                < limit.per_thread_burst
            }
            if len(self._threads.keys() | thread_ids) > limit.max_threads:
                wait = min(
                    (limit.per_thread_burst - bucket.tokens) / limit.per_thread_rate
                    + bucket.updated
                    - now
                    for key, bucket in self._threads.items()
                    if key not in thread_ids
                )
                raise TransportError("local_rate_limited", retry_after=max(0.0, wait))
        remaining = {
            key: bucket.available(now, limit.per_thread_rate, limit.per_thread_burst)
            for key in thread_ids
            if (bucket := self._threads.get(key)) is not None
        }
        lowest = min(remaining.values(), default=limit.per_thread_burst)
        if lowest < 1:
            raise TransportError(
                "local_rate_limited", retry_after=(1 - lowest) / limit.per_thread_rate
            )
        self._account = _Bucket(available - cost, now)
        for key in thread_ids:
            self._threads[key] = _Bucket(
                remaining.get(key, limit.per_thread_burst) - 1, now
            )


def thread_key(value: object) -> str | None:  # Thống nhất ID giữa HTTP và bridge.
    """Chuẩn hóa ID giữa gửi HTTP và bridge, giới hạn dữ liệu giữ trong RAM."""
    if type(value) is not int and not isinstance(value, str):
        return None
    key = str(value).strip()
    if not 0 < len(key) <= 128:
        return None
    if key.endswith("@msgr"):
        key = key.removesuffix("@msgr")
    return key or None


def _retry_after(value: str | None) -> float:  # Đổi Retry-After thành số giây chờ.
    if value:
        value = value.strip()
        if value.isascii() and value.isdecimal():
            delay = float(value)
            return max(1.0, delay) if math.isfinite(delay) else 60.0
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is not None:
                return max(1.0, date.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            # Header lỗi được xử lý như phản hồi không có Retry-After.
            return 60.0
    return 60.0


_AUTH_CODES = {
    "190",
    "AUTH_REQUIRED",
    "CHECKPOINT_REQUIRED",
    "LOGIN_REQUIRED",
    "SESSION_EXPIRED",
    "COOKIE_EXPIRED",
}
_TOKEN_CODES = {
    "FB_DTSG_EXPIRED",
    "INVALID_FB_DTSG",
    "CSRF_TOKEN_EXPIRED",
    "INVALID_CSRF_TOKEN",
}
_RATE_CODES = {"429", "RATE_LIMITED", "RATE_LIMIT_EXCEEDED", "TOO_MANY_REQUESTS"}
_AUTH_ROUTES = {"login", "login.php", "checkpoint", "two_step_verification"}


def _is_auth_route(location: str) -> bool:  # Nhận diện đường dẫn xác thực.
    try:
        path = httpx.URL(location.strip()).path
    except httpx.InvalidURL:
        return False
    return path.lstrip("/").partition("/")[0].casefold() in _AUTH_ROUTES


class _AuthFormParser(HTMLParser):
    found = False

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:  # Đánh dấu biểu mẫu gửi tới trang xác thực.
        if tag == "form" and any(
            name == "action" and value is not None and _is_auth_route(value)
            for name, value in attrs
        ):
            self.found = True


def has_auth_form(response: httpx.Response) -> bool:  # Tìm mẫu xác thực trong HTML.
    # Trang xác thực có thể được trả trực tiếp với HTTP 200.
    body = response.content[: 128 * 1024].removeprefix(b"\xef\xbb\xbf").lstrip()
    if not body.startswith(b"<"):
        return False
    parser = _AuthFormParser()
    try:
        parser.feed(body.decode("utf-8", errors="replace"))
    except (ValueError, AssertionError):
        # Giữ kết quả đã xác nhận nếu phần HTML sau form bị lỗi.
        return parser.found
    return parser.found


def _error_fields(
    payload: object,
) -> Iterable[Mapping[str, object]]:  # Duyệt lỗi ở gốc và các trường lỗi lồng nhau.
    if not isinstance(payload, dict):
        return
    if "error" in payload or "errorSummary" in payload:
        yield payload
        if isinstance(payload.get("error"), dict):
            yield payload["error"]
    errors = payload.get("errors")
    if isinstance(errors, list):
        yield from (error for error in errors[:32] if isinstance(error, dict))


def _error_envelopes(
    body: bytes, *, graphql_batch: bool
) -> Iterable[object]:  # Đọc từng khối JSON có thể chứa lỗi.
    text = body.decode("utf-8").strip()
    if not graphql_batch:
        yield json.loads(text)
        return

    # Endpoint batch đặt lỗi của truy vấn đọc trong o0, trước object tổng kết.
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        payload, index = decoder.raw_decode(text, index)
        yield payload
        if isinstance(payload, dict):
            yield payload.get("o0")
        while index < len(text) and text[index].isspace():
            index += 1


def _structured_signals(
    response: httpx.Response, *, graphql_batch: bool
) -> set[str]:  # Thu thập dấu hiệu lỗi trong phản hồi JSON.
    # Đọc envelope lỗi, không suy đoán từ nội dung chat hoặc cả trang HTML.
    if len(response.content) > 2 * 1024 * 1024:
        return set()
    body = response.content.lstrip().removeprefix(b"for (;;);").lstrip()
    if not body.startswith(b"{"):
        return set()
    signals: set[str] = set()
    try:
        for payload in _error_envelopes(body, graphql_batch=graphql_batch):
            for item in _error_fields(payload):
                signals.update(_field_signals(item))
    except (ValueError, RecursionError):
        # Các dấu hiệu đã đọc hợp lệ vẫn có giá trị nếu footer bị lỗi.
        return signals
    return signals


def _field_signals(
    item: Mapping[str, object],
) -> Iterable[str]:  # Đọc mã lỗi và nhận diện lỗi xác thực.
    extensions = item.get("extensions")
    value = extensions.get("code") if isinstance(extensions, dict) else None
    for code in (item.get("error"), item.get("code"), item.get("type"), value):
        if isinstance(code, (int, str)):
            yield str(code).upper()
    for field in ("errorSummary", "errorDescription", "message"):
        detail = item.get(field)
        if not isinstance(detail, str):
            continue
        phrase = detail[:500].casefold()
        if "checkpoint" in phrase or "login required" in phrase:
            yield "AUTH_REQUIRED"
        if ("fb_dtsg" in phrase or "csrf token" in phrase) and any(
            word in phrase for word in ("expired", "invalid")
        ):
            yield "INVALID_CSRF_TOKEN"


def response_signal(
    response: httpx.Response,
    *,
    graphql_batch: bool = False,
    check_auth_form: bool = False,
) -> tuple[_Reasons | None, float | None]:  # Phân loại lỗi phiên và giới hạn lưu lượng.
    if (
        response.status_code == 401
        or (
            response.is_redirect
            and _is_auth_route(response.headers.get("Location", ""))
        )
        or (check_auth_form and has_auth_form(response))
    ):
        return "auth_required", None
    signals = _structured_signals(response, graphql_batch=graphql_batch)
    if signals & _AUTH_CODES:
        return "auth_required", None
    retry_after = response.headers.get("Retry-After")
    if (
        signals & _RATE_CODES
        or response.status_code == 429
        or (response.status_code == 503 and retry_after is not None)
    ):
        return "rate_limited", _retry_after(retry_after)
    if signals & _TOKEN_CODES:
        return "session_token_expired", None
    return None, None
