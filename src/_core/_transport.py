"""Vòng đời HTTP, refresh token và giới hạn lưu lượng của một tài khoản."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from contextvars import Token
from typing import Any

import httpx

from _core._http import (
    _ACTIVE_TRANSPORT,
    _SESSION_HOSTS,
    _RequestOptions,
    _socks_hooks,
    normalize_proxy,
)
from _core._session import _build_home_request, _parse_home_response
from _core._storage import EncryptedFileSessionStorage, RedisSessionStorage
from _core._traffic import (
    SendRateLimit,
    TransportError,
    _AccountTraffic,
    has_auth_form,
    response_signal,
    thread_key,
)
from _core._utils import parse_cookie_string

_REFRESH_INTERVAL = 30.0
_TOKEN_FORM_FIELDS = {
    "fb_dtsg": "fb_dtsg",
    "jazoest": "jazoest",
    "__rev": "clientRevision",
}
_HTTP_SEND_PATH = "/messaging/send/"
_GRAPHQL_BATCH_PATH = "/api/graphqlbatch/"
_BRIDGE_SEND_METHODS = frozenset(
    {
        "sendMessage",
        "sendImage",
        "sendFile",
        "sendE2EEMessage",
        "sendE2EEImage",
        "sendE2EEAudio",
        "sendE2EEVideo",
        "sendE2EEDocument",
        "sendE2EESticker",
    }
)


def _http_send_targets(form: object) -> tuple[str, ...]:  # Tách ID người nhận tin.
    if not isinstance(form, Mapping):
        return ()
    for field in ("thread_fbid", "other_user_fbid"):
        if key := thread_key(form.get(field)):
            return (key,)
    # specific_to_list kết thúc bằng ID của chính người gửi.
    recipients = [
        value.removeprefix("fbid:")
        for field, value in form.items()
        if isinstance(field, str)
        and field.startswith("specific_to_list[")
        and isinstance(value, str)
        and value.startswith("fbid:")
    ]
    return tuple(key for value in recipients[:-1] if (key := thread_key(value)))


class AccountTransport:
    """Dùng trong async with, gọi dataGetHome trong cùng scope để mở phiên."""

    def __init__(
        self,
        *,
        proxy: str | None = None,
        rate_limit: SendRateLimit | None = None,
        http2: bool = True,
    ) -> None:  # Cấu hình proxy, HTTP và hạn mức tài khoản.
        self._proxy = normalize_proxy(proxy)
        self._http2 = http2
        self._traffic = _AccountTraffic(rate_limit or SendRateLimit())
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._scope: Token[AccountTransport | None] | None = None
        self._lock = asyncio.Lock()
        self._cookie = ""
        self._cookies: dict[str, str] = {}
        self._session: dict[str, Any] | None = None
        self._storage: EncryptedFileSessionStorage | RedisSessionStorage | None = None
        self._generation = 0
        self._next_refresh = 0.0
        self._token_expired = False
        self._used = False

    async def __aenter__(self) -> AccountTransport:  # Gắn client HTTP vào ngữ cảnh.
        if self._used:
            raise RuntimeError("Cần tạo AccountTransport mới cho mỗi vòng đời phiên.")
        client = httpx.AsyncClient(
            http2=self._http2,
            proxy=self._proxy,
            event_hooks=_socks_hooks(self._proxy),
            trust_env=False,
            limits=httpx.Limits(
                max_connections=16, max_keepalive_connections=8, keepalive_expiry=60
            ),
        )
        self._loop = asyncio.get_running_loop()
        self._client = client
        self._used = True
        self._scope = _ACTIVE_TRANSPORT.set(self)
        return self

    async def __aexit__(self, *exc: object) -> None:  # Đóng client và dọn phiên.
        if self._scope is not None:
            _ACTIVE_TRANSPORT.reset(self._scope)
            self._scope = None
        self._traffic.close()
        self._cookie = ""
        self._cookies = {}
        self._session = None
        self._storage = None
        self._proxy = None
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _require_client(self) -> httpx.AsyncClient:  # Kiểm tra client và event loop.
        if self._client is None:
            raise TransportError("account_closed")
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError(
                "AccountTransport phải dùng cùng event loop đã mở phiên."
            )
        return self._client

    def _request_from_worker(
        self, method: str, options: _RequestOptions
    ) -> httpx.Response:  # Chuyển yêu cầu từ worker về event loop của phiên.
        loop = self._loop
        if self._client is None or loop is None or not loop.is_running():
            raise TransportError("account_closed")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise RuntimeError(
                "Dùng API async khi gọi trong event loop của AccountTransport."
            )
        return asyncio.run_coroutine_threadsafe(
            self._request(method, options), loop
        ).result()

    def _check_response(
        self,
        response: httpx.Response,
        *,
        graphql_batch: bool = False,
        check_auth_form: bool = False,
    ) -> bool:  # Phát hiện lỗi phiên và áp dụng giới hạn gửi.
        reason, delay = response_signal(
            response, graphql_batch=graphql_batch, check_auth_form=check_auth_form
        )
        if reason == "auth_required":
            self._traffic.require_auth()
            raise TransportError(reason)
        if reason == "rate_limited" and delay is not None:
            self._traffic.cool_down(delay)
            raise TransportError(reason, retry_after=delay)
        return reason == "session_token_expired"

    async def _fetch_session(
        self, cookies: str, actor: str
    ) -> dict[str, Any] | None:  # Tải phiên và đối chiếu ID tài khoản.
        client = self._require_client()
        request = _build_home_request(cookies)
        self._traffic.admit()
        try:
            response = await client.get(
                request["url"], headers=request["headers"], timeout=request["timeout"]
            )
            if self._check_response(response):
                raise TransportError("session_refresh_failed")
            response.raise_for_status()
        except httpx.HTTPError:
            raise TransportError("session_refresh_failed") from None
        session = _parse_home_response(response.text, cookies)
        if (session is None and has_auth_form(response)) or (
            session is not None and session["FacebookID"] != actor
        ):
            self._traffic.require_auth()
            raise TransportError("auth_required")
        return session

    async def _bootstrap(
        self,
        cookies: str,
        storage: EncryptedFileSessionStorage | RedisSessionStorage | None,
        expected_cookie: str | None,
    ) -> dict[str, Any] | None:  # Mở hoặc dùng lại phiên của cùng tài khoản.
        self._require_client()
        values = parse_cookie_string(cookies)
        actor = values.get("c_user", "")
        if (
            not cookies.isascii()
            or "\r" in cookies
            or "\n" in cookies
            or not (actor.isdecimal() and values.get("xs"))
        ):
            raise ValueError("Cần cookie Facebook hợp lệ có c_user và xs.")
        async with self._lock:
            self._traffic.admit()
            if self._session is not None:
                if values != self._cookies or storage is not self._storage:
                    raise ValueError(
                        "Mỗi AccountTransport chỉ quản lý một phiên tài khoản."
                    )
                return self._session
            session = await self._fetch_session(cookies, actor)
            if session is not None:
                if storage is not None:
                    await storage.asave_session(
                        session, expected_cookie=expected_cookie
                    )
                self._traffic.admit()
                self._cookie = cookies
                self._cookies = values
                self._session = session
                self._storage = storage
            return session

    def _refresh_retry_after(
        self, now: float | None = None
    ) -> float:  # Tính thời gian chờ làm mới token, tối đa 30 giây.
        if now is None:
            now = time.monotonic()
        # Khi đồng hồ chưa nhảy, phép trừ mốc đã làm tròn có thể vượt 30 giây.
        return min(_REFRESH_INTERVAL, max(0.0, self._next_refresh - now))

    async def _refresh(self, generation: int) -> None:  # Gộp yêu cầu làm mới token.
        async with self._lock:
            self._traffic.admit()
            if generation != self._generation:
                return
            now = time.monotonic()
            if now < self._next_refresh:
                raise TransportError(
                    "session_refresh_failed", retry_after=self._refresh_retry_after(now)
                )
            self._next_refresh = now + _REFRESH_INTERVAL
            session = self._session
            if session is None:
                raise TransportError("session_refresh_failed")
            cookies = self._cookie
            fresh = await self._fetch_session(cookies, self._cookies["c_user"])
            if fresh is None or all(
                fresh.get(field) == session.get(field)
                for field in ("fb_dtsg", "jazoest")
            ):
                raise TransportError("session_refresh_failed")
            self._traffic.admit()
            if self._storage is not None:
                await self._storage.asave_session(fresh, expected_cookie=cookies)
            self._traffic.admit()
            # Mọi feature đang giữ cùng dict sẽ đọc token mới ở lần xây request sau.
            session.update(fresh)
            self._generation += 1
            self._token_expired = False

    async def _request(
        self, method: str, options: _RequestOptions, *, replayed: bool = False
    ) -> httpx.Response:  # Gửi HTTPS và chỉ thử lại truy vấn đọc hợp lệ.
        client = self._require_client()
        if options.proxy_overridden or not options.verify:
            raise ValueError("Cấu hình proxy/TLS thuộc AccountTransport của phiên.")
        if (
            options.url.scheme != "https"
            or options.url.host not in _SESSION_HOSTS
            or options.url.port not in (None, 443)
            or options.url.userinfo
        ):
            raise ValueError("Phiên Facebook chỉ dùng HTTPS trên cổng chuẩn.")
        session = self._session
        if session is None:
            raise RuntimeError(
                "Gọi dataGetHome trong AccountTransport trước khi dùng API."
            )
        kwargs = options.kwargs.copy()
        headers = httpx.Headers(kwargs.pop("headers", {}))
        cookie_header = headers.get("cookie")
        cookie_values = kwargs.pop("cookies", None)
        if (
            (cookie_header is None and cookie_values is None)
            or (
                cookie_header is not None
                and parse_cookie_string(cookie_header) != self._cookies
            )
            or (cookie_values is not None and cookie_values != self._cookies)
        ):
            raise ValueError("Request không khớp cookie của phiên đang mở.")
        if self._token_expired:
            await self._refresh(self._generation)
            # The replacement token may already have failed while we waited.
            if self._token_expired:
                raise TransportError(
                    "session_refresh_failed", retry_after=self._refresh_retry_after()
                )
        headers["cookie"] = self._cookie
        headers["host"] = options.url.host
        for name in ("connection", "keep-alive", "proxy-connection", "upgrade"):
            if name in headers:
                del headers[name]
        form = kwargs.get("data")
        if isinstance(form, dict):
            kwargs["data"] = {
                key: (
                    session[_TOKEN_FORM_FIELDS[key]]
                    if key in _TOKEN_FORM_FIELDS
                    else value
                )
                for key, value in form.items()
            }
        kwargs.pop("follow_redirects", None)
        generation = self._generation
        targets = (
            _http_send_targets(form) if options.url.path == _HTTP_SEND_PATH else None
        )
        self._traffic.admit(targets)
        response = await client.request(
            method,
            options.url,
            headers=headers,
            timeout=options.timeout,
            follow_redirects=False,
            **kwargs,
        )
        graphql_batch = (
            options.url.host == "www.facebook.com"
            and options.url.path == _GRAPHQL_BATCH_PATH
        )
        if self._check_response(
            response, graphql_batch=graphql_batch, check_auth_form=True
        ):
            if generation == self._generation:
                self._token_expired = True
            if not replayed:
                await self._refresh(generation)
            if self._token_expired:
                raise TransportError(
                    "session_token_expired", retry_after=self._refresh_retry_after()
                )
            if (
                not replayed
                and options.read_only
                and graphql_batch
                and method == "POST"
                and isinstance(form, dict)
                and not {"files", "content", "json"}.intersection(kwargs)
            ):
                return await self._request(method, options, replayed=True)
            raise TransportError("session_token_expired", session_refreshed=True)
        return response

    def _resolve_proxy(
        self, explicit_proxy: str | None = None
    ) -> str | None:  # Từ chối proxy khác với proxy của phiên.
        if self._client is None:
            raise TransportError("account_closed")
        normalized = normalize_proxy(explicit_proxy)
        if normalized is not None and normalized != self._proxy:
            raise ValueError("Cấu hình proxy/TLS thuộc AccountTransport của phiên.")
        return self._proxy

    def _validate_session_cookies(
        self, cookies: object, *, message: str
    ) -> None:  # Đối chiếu c_user và xs với phiên đang mở.
        parsed: Mapping[str, Any] | None
        if isinstance(cookies, str):
            parsed = parse_cookie_string(cookies)
        elif isinstance(cookies, Mapping):
            parsed = cookies
        else:
            parsed = None
        session_cookies = self._cookies
        if (
            parsed is None
            or not session_cookies
            or any(parsed.get(key) != session_cookies[key] for key in ("c_user", "xs"))
        ):
            raise ValueError(message)

    def _admit_mqtt_connect(
        self, data_fb: Mapping[str, Any]
    ) -> str | None:  # Cho MQTT kết nối cả khi tạm ngừng gửi.
        if self._client is None:
            raise TransportError("account_closed")
        self._validate_session_cookies(
            data_fb.get("cookieFacebook") if isinstance(data_fb, Mapping) else None,
            message="MQTT không khớp cookie của phiên đang mở.",
        )
        self._traffic.admit(allow_during_cooldown=True)
        return self._proxy

    def _admit_mqtt_publish(
        self, data_fb: Mapping[str, Any], *, target: object = None
    ) -> str | None:  # Kiểm tra phiên và trừ lượt gửi MQTT.
        if self._client is None:
            raise TransportError("account_closed")
        self._validate_session_cookies(
            data_fb.get("cookieFacebook") if isinstance(data_fb, Mapping) else None,
            message="MQTT không khớp cookie của phiên đang mở.",
        )
        key = thread_key(target)
        self._traffic.admit((key,) if key else ())
        return self._proxy

    def _admit_bridge_rpc(
        self, method: str, params: Mapping[str, object]
    ) -> None:  # Áp dụng giới hạn theo loại lệnh RPC.
        if method in {"hello", "isConnected", "disconnect"}:
            return
        if method == "newClient":
            self._validate_session_cookies(
                params.get("cookies"),
                message="Bridge không khớp cookie của phiên đang mở.",
            )
        if method in _BRIDGE_SEND_METHODS:
            target = thread_key(params.get("chatJid") or params.get("threadId"))
            self._traffic.admit((target,) if target else ())
        else:
            # Cooldown chặn lệnh gửi, vẫn cho listener kết nối lại để nhận tin.
            self._traffic.admit(
                allow_during_cooldown=method in {"newClient", "connect", "connectE2EE"}
            )

    def _require_auth(self) -> None:  # Chặn lưu lượng đến khi xác thực lại.
        self._traffic.require_auth()
