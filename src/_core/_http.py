"""HTTPX transport dùng chung cho API đồng bộ và bất đồng bộ."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from inspect import iscoroutine
from typing import TYPE_CHECKING, Any, TypeAlias, overload
from urllib.request import getproxies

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


def current_account_transport() -> AccountTransport | None:  # Lấy transport hiện hành.
    return _ACTIVE_TRANSPORT.get()


def resolve_account_proxy(
    explicit_proxy: str | None = None,
    *,
    transport: AccountTransport | None = None,
) -> str | None:  # Chọn proxy theo cấu hình tài khoản.
    """Giải quyết proxy hiệu lực và ngăn ghi đè khác với AccountTransport."""
    active = transport if transport is not None else current_account_transport()
    if active is not None:
        return active._resolve_proxy(explicit_proxy)
    return normalize_proxy(explicit_proxy)


def normalize_proxy(value: str | None) -> str | None:  # Chuẩn hóa URL proxy.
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


class _SocksTrace:
    """Release a SOCKS stream if setup fails before the pool takes ownership."""

    def __init__(
        self, request: httpx.Request, *, blocking: bool
    ) -> None:  # Xác định khi nào bàn giao kết nối SOCKS.
        # Redirects copy extensions and can change the target scheme.
        previous = request.extensions.get("trace")
        self._previous: Callable[..., Any] | None = (
            previous._previous if isinstance(previous, _SocksTrace) else previous
        )
        self._handoff = (
            "socks.start_tls.complete"
            if request.url.scheme == "https"
            else "socks.setup_socks5_connection.complete"
        )
        self._blocking = blocking
        self._stream: Any = None

    def _release(self, name: str, interrupted: bool) -> Any:  # Tách luồng lỗi để đóng.
        if interrupted or name in (
            "socks.setup_socks5_connection.failed",
            "socks.start_tls.failed",
        ):
            stream, self._stream = self._stream, None
            return stream
        if name == self._handoff:
            self._stream = None
        return None

    def __call__(self, name: str, info: dict[str, Any]) -> Any:  # Theo dõi luồng SOCKS.
        # httpcore 1.0.9 leaves this stream unowned if negotiation fails.
        # Retain only the stream, never SOCKS handshake arguments or credentials.
        if name in ("socks.connect_tcp.complete", "socks.start_tls.complete"):
            self._stream = info.get("return_value")
        if not self._blocking:
            return self._async_trace(name, info)
        interrupted = True
        try:
            if self._previous is not None:
                result = self._previous(name, info)
                if iscoroutine(result):
                    result.close()
                    raise TypeError(
                        "Blocking HTTP requires a synchronous trace callback."
                    )
            interrupted = False
        finally:
            stream = self._release(name, interrupted)
            if stream is not None:
                stream.close()

    async def _async_trace(
        self, name: str, info: dict[str, Any]
    ) -> None:  # Chờ callback và đóng luồng nếu có lỗi.
        interrupted = True
        try:
            if self._previous is not None:
                await self._previous(name, info)
            interrupted = False
        finally:
            stream = self._release(name, interrupted)
            if stream is not None:
                await stream.aclose()


def _socks_hooks(
    proxy: str | None, *, blocking: bool = False, trust_env: bool = False
) -> dict[str, list[Callable[..., Any]]] | None:  # Tạo hook theo dõi kết nối SOCKS5.
    if proxy is None and trust_env:
        # Leave route selection, including NO_PROXY, entirely to HTTPX.
        proxies = getproxies()
        if not any(
            proxies.get(key, "").lower().startswith(("socks5://", "socks5h://"))
            for key in ("http", "https", "all")
        ):
            return None
    elif not proxy or not proxy.startswith("socks5://"):
        return None

    def install(request: httpx.Request) -> None:  # Gắn bộ theo dõi SOCKS vào yêu cầu.
        request.extensions["trace"] = _SocksTrace(request, blocking=blocking)

    async def install_async(
        request: httpx.Request,
    ) -> None:  # Gắn hook SOCKS cho I/O bất đồng bộ.
        install(request)

    return {"request": [install if blocking else install_async]}


def _request_options(
    request_kwargs: Mapping[str, Any],
) -> _RequestOptions:  # Tách tùy chọn HTTP và chọn tuyến proxy.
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


def _apply_injected_options(
    options: _RequestOptions, request_kwargs: Mapping[str, Any]
) -> None:  # Chặn đổi proxy, áp dụng timeout nếu có.
    if options.proxy_overridden:
        raise ValueError("Cấu hình proxy khi tạo client, không truyền theo request.")
    # Omission inherits the client's phase limits. Explicit None disables them.
    if "timeout" in request_kwargs:
        options.kwargs["timeout"] = options.timeout


@overload
def _dispatch(
    client: httpx.Client, method: str, options: _RequestOptions
) -> httpx.Response: ...  # Trả thẳng phản hồi với client đồng bộ.


@overload
def _dispatch(
    client: httpx.AsyncClient, method: str, options: _RequestOptions
) -> Awaitable[httpx.Response]: ...  # Trả về Awaitable với client bất đồng bộ.


def _dispatch(
    client: httpx.Client | httpx.AsyncClient, method: str, options: _RequestOptions
) -> httpx.Response | Awaitable[httpx.Response]:  # Chỉ gắn cookie khi gửi lần đầu.
    kwargs = options.kwargs
    if "cookies" not in kwargs:
        send = client.post if method == "POST" else client.get
        return send(options.url, **kwargs)

    # Merge cookies on the first request only. The client's jar still controls
    # redirects and subsequent calls. Only send() accepts these two overrides.
    send_options: dict[str, Any] = {
        key: kwargs.pop(key) for key in ("auth", "follow_redirects") if key in kwargs
    }
    request = client.build_request(method, options.url, **kwargs)
    return client.send(request, **send_options)


def _request_blocking(
    method: str, request_kwargs: Mapping[str, Any], client: httpx.Client | None
) -> httpx.Response:  # Chọn client và gửi yêu cầu đồng bộ.
    options = _request_options(request_kwargs)
    scoped = current_account_transport()
    if scoped is not None and options.url.host in _SESSION_HOSTS:
        if client is not None:
            raise ValueError("AccountTransport đã sở hữu client cho phiên này.")
        return scoped._request_from_worker(method, options)
    if client is not None:
        _apply_injected_options(options, request_kwargs)
        return _dispatch(client, method, options)
    trust_env = not options.proxy_overridden
    with httpx.Client(
        verify=options.verify,
        proxy=options.proxy,
        event_hooks=_socks_hooks(options.proxy, blocking=True, trust_env=trust_env),
        trust_env=trust_env,
        timeout=options.timeout,
    ) as owned_client:
        return _dispatch(owned_client, method, options)


async def _request_async(
    method: str, request_kwargs: Mapping[str, Any], client: httpx.AsyncClient | None
) -> httpx.Response:  # Chọn client và gửi yêu cầu bất đồng bộ.
    options = _request_options(request_kwargs)
    scoped = current_account_transport()
    if scoped is not None and options.url.host in _SESSION_HOSTS:
        if client is not None:
            raise ValueError("AccountTransport đã sở hữu client cho phiên này.")
        return await scoped._request(method, options)
    if client is not None:
        _apply_injected_options(options, request_kwargs)
        return await _dispatch(client, method, options)
    trust_env = not options.proxy_overridden
    async with httpx.AsyncClient(
        verify=options.verify,
        proxy=options.proxy,
        event_hooks=_socks_hooks(options.proxy, trust_env=trust_env),
        trust_env=trust_env,
        timeout=options.timeout,
    ) as owned_client:
        return await _dispatch(owned_client, method, options)


def post_blocking(
    request_kwargs: dict[str, Any], *, client: httpx.Client | None = None
) -> httpx.Response:  # Gửi yêu cầu POST đồng bộ.
    return _request_blocking("POST", request_kwargs, client)


def get_blocking(
    request_kwargs: dict[str, Any], *, client: httpx.Client | None = None
) -> httpx.Response:  # Gửi yêu cầu GET đồng bộ.
    return _request_blocking("GET", request_kwargs, client)


async def post_async(
    request_kwargs: dict[str, Any], *, client: httpx.AsyncClient | None = None
) -> httpx.Response:  # Gửi yêu cầu POST bất đồng bộ.
    return await _request_async("POST", request_kwargs, client)


async def get_async(
    request_kwargs: dict[str, Any], *, client: httpx.AsyncClient | None = None
) -> httpx.Response:  # Gửi yêu cầu GET bất đồng bộ.
    return await _request_async("GET", request_kwargs, client)
