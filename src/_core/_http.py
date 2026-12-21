"""HTTPX transport dùng chung cho API đồng bộ và bất đồng bộ."""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias

import httpx

if TYPE_CHECKING:
    from _core._transport import AccountTransport

DEFAULT_TIMEOUT = 60.0
TimeoutValue: TypeAlias = float | httpx.Timeout | None
_SESSION_HOSTS = frozenset({"www.facebook.com", "upload.facebook.com"})
_ACTIVE_TRANSPORT: ContextVar[AccountTransport | None] = ContextVar(
    "fbchat_account_transport", default=None
)


@dataclass(frozen=True)
class _RequestOptions:
    url: httpx.URL
    verify: bool
    timeout: TimeoutValue
    proxy: str | None
    proxy_overridden: bool
    read_only: bool
    kwargs: dict[str, Any]


def current_account_transport() -> AccountTransport | None:
    return _ACTIVE_TRANSPORT.get()


def resolve_account_proxy(
    explicit_proxy: str | None = None,
    *,
    transport: AccountTransport | None = None,
) -> str | None:
    """Giải quyết proxy hiệu lực và ngăn ghi đè khác với AccountTransport."""
    active = transport if transport is not None else current_account_transport()
    if active is not None:
        return active._resolve_proxy(explicit_proxy)
    return normalize_proxy(explicit_proxy)


def normalize_proxy(value: str | None) -> str | None:
    """Hỗ trợ URL proxy cố định và định dạng ip:port cũ."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Proxy phải là URL hoặc địa chỉ host:port.")
    value = value.strip()
    if not value:
        raise ValueError("URL proxy không được rỗng.")
    try:
        url = httpx.URL(value if "://" in value else f"http://{value}")
    except (ValueError, httpx.InvalidURL):
        raise ValueError("URL proxy không hợp lệ.") from None
    if (
        url.scheme not in {"http", "https", "socks5"}
        or not url.host
        or url.raw_path != b"/"
        or url.fragment
    ):
        raise ValueError("Proxy cần dùng HTTP, HTTPS hoặc SOCKS5, không kèm path.")
    return str(url)


def _request_options(request_kwargs: Mapping[str, Any]) -> _RequestOptions:
    kwargs = dict(request_kwargs)
    url = httpx.URL(kwargs.pop("url"))
    verify = bool(kwargs.pop("verify", True))
    timeout = kwargs.pop("timeout", DEFAULT_TIMEOUT)
    proxy = kwargs.pop("proxy", None)
    legacy = kwargs.pop("proxies", None)
    read_only = kwargs.pop("_read_only", False) is True
    proxy_overridden = proxy is not None or legacy is not None
    if proxy is not None and legacy is not None:
        raise ValueError("Chỉ truyền một trong hai tham số proxy và proxies.")
    if isinstance(legacy, Mapping):
        if set(legacy) - {"http", "http://", "https", "https://", "all", "all://"}:
            raise ValueError("Mapping proxies chỉ nhận scheme http, https hoặc all.")
        # Kiểm tra cả cấu hình chưa dùng để lỗi gõ sai không bị bỏ qua.
        routes = {key: normalize_proxy(value) for key, value in legacy.items()}
        proxy = next(
            (
                routes[key]
                for key in (f"{url.scheme}://", url.scheme, "all://", "all")
                if key in routes
            ),
            None,
        )
    elif legacy is not None:
        proxy = legacy
    return _RequestOptions(
        url,
        verify,
        timeout,
        normalize_proxy(proxy),
        proxy_overridden,
        read_only,
        kwargs,
    )


def _injected_kwargs(
    options: _RequestOptions, request_kwargs: Mapping[str, Any]
) -> dict[str, Any]:
    if options.proxy_overridden:
        raise ValueError("Cấu hình proxy khi tạo client, không truyền theo request.")
    # Omission inherits the client's phase limits. Explicit None disables them.
    if "timeout" in request_kwargs:
        return {**options.kwargs, "timeout": options.timeout}
    return options.kwargs


def _request_blocking(
    method: str, request_kwargs: Mapping[str, Any], client: httpx.Client | None
) -> httpx.Response:
    options = _request_options(request_kwargs)
    scoped = current_account_transport()
    if scoped is not None and options.url.host in _SESSION_HOSTS:
        if client is not None:
            raise ValueError("AccountTransport đã sở hữu client cho phiên này.")
        return scoped._request_from_worker(method, options)
    if client is not None:
        send = client.post if method == "POST" else client.get
        return send(options.url, **_injected_kwargs(options, request_kwargs))
    with httpx.Client(
        verify=options.verify,
        proxy=options.proxy,
        trust_env=not options.proxy_overridden,
        timeout=options.timeout,
    ) as owned_client:
        if method == "POST":
            return owned_client.post(options.url, **options.kwargs)
        return owned_client.get(options.url, **options.kwargs)


async def _request_async(
    method: str, request_kwargs: Mapping[str, Any], client: httpx.AsyncClient | None
) -> httpx.Response:
    options = _request_options(request_kwargs)
    scoped = current_account_transport()
    if scoped is not None and options.url.host in _SESSION_HOSTS:
        if client is not None:
            raise ValueError("AccountTransport đã sở hữu client cho phiên này.")
        return await scoped._request(method, options)
    if client is not None:
        send = client.post if method == "POST" else client.get
        return await send(options.url, **_injected_kwargs(options, request_kwargs))
    async with httpx.AsyncClient(
        verify=options.verify,
        proxy=options.proxy,
        trust_env=not options.proxy_overridden,
        timeout=options.timeout,
    ) as owned_client:
        async_send = owned_client.post if method == "POST" else owned_client.get
        return await async_send(options.url, **options.kwargs)


def post_blocking(
    request_kwargs: dict[str, Any], *, client: httpx.Client | None = None
) -> httpx.Response:
    return _request_blocking("POST", request_kwargs, client)


def get_blocking(
    request_kwargs: dict[str, Any], *, client: httpx.Client | None = None
) -> httpx.Response:
    return _request_blocking("GET", request_kwargs, client)


async def post_async(
    request_kwargs: dict[str, Any], *, client: httpx.AsyncClient | None = None
) -> httpx.Response:
    return await _request_async("POST", request_kwargs, client)


async def get_async(
    request_kwargs: dict[str, Any], *, client: httpx.AsyncClient | None = None
) -> httpx.Response:
    return await _request_async("GET", request_kwargs, client)
