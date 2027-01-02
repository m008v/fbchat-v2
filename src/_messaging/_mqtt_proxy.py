"""Đường hầm socket thuần Python (HTTP CONNECT / SOCKS5) cho MQTT WebSocket.

Tách riêng khỏi `_listening.py` và `_editMessage.py` để mọi kết nối MQTT qua
`paho-mqtt` đều tôn trọng proxy của `AccountTransport` mà không cần cài thêm
`PySocks`, đồng thời fail-closed tuyệt đối (không bao giờ âm thầm bỏ qua proxy
và rò IP thật).
"""

from __future__ import annotations

import base64
import contextlib
import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

import httpx

from _core._http import normalize_proxy

_MAX_HTTP_PROXY_HEADER_BYTES = 16 * 1024
_DEFAULT_PROXY_PORTS = {
    "http": 80,
    "socks5": 1080,
}


class MQTTProxyConfigError(ValueError):
    """Cấu hình proxy không hợp lệ hoặc không được MQTT WebSocket hỗ trợ."""


class MQTTProxyError(OSError):
    """Lỗi thiết lập đường hầm proxy cho kết nối MQTT."""

    def __init__(
        self, message: str, *, reason: str = "network"
    ) -> None:  # Gắn nguyên nhân vào lỗi kết nối proxy.
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class MQTTProxySpec:
    """Thông số proxy đã chuẩn hóa cho kết nối MQTT."""

    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    @property
    def redacted_url(self) -> str:  # Tạo URL proxy đã bỏ thông tin đăng nhập.
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"


def _contains_control_chars(value: str) -> bool:  # Phát hiện ký tự điều khiển ASCII.
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def parse_mqtt_proxy(proxy: str | None) -> MQTTProxySpec | None:  # Đọc cấu hình proxy.
    """Chuẩn hóa và xác thực URL proxy cho MQTT WebSocket (fail-closed)."""
    normalized = normalize_proxy(proxy)
    if normalized is None:
        return None
    url = httpx.URL(normalized)
    if url.scheme == "https":
        raise MQTTProxyConfigError(
            "MQTT WebSocket hiện hỗ trợ proxy http:// và socks5://; "
            "hãy dùng Go bridge (listeningE2EEEvent) hoặc proxy HTTP/SOCKS5 "
            "để không rò IP trực tiếp."
        )
    if url.scheme not in _DEFAULT_PROXY_PORTS or not url.host:
        raise MQTTProxyConfigError(
            "Proxy MQTT phải dùng scheme http:// hoặc socks5://."
        )

    port = url.port if url.port is not None else _DEFAULT_PROXY_PORTS[url.scheme]
    if not (1 <= port <= 65535):
        raise MQTTProxyConfigError("Cổng proxy MQTT không hợp lệ.")

    username: str | None = None
    password: str | None = None
    if url.userinfo:
        username = unquote(url.username)
        password = unquote(url.password)
        if _contains_control_chars(username) or _contains_control_chars(password):
            raise MQTTProxyConfigError(
                "Thông tin xác thực proxy chứa ký tự điều khiển không hợp lệ."
            )
        if url.scheme == "socks5":
            if (
                len(username.encode("utf-8")) > 255
                or len(password.encode("utf-8")) > 255
            ):
                raise MQTTProxyConfigError(
                    "Username/password SOCKS5 vượt quá giới hạn 255 byte của RFC 1929."
                )

    return MQTTProxySpec(
        scheme=url.scheme,
        host=url.host,
        port=port,
        username=username,
        password=password,
    )


def _validate_target(
    target_host: str, target_port: int
) -> tuple[str, int]:  # Kiểm tra địa chỉ và cổng đích MQTT.
    if not isinstance(target_host, str):
        raise MQTTProxyConfigError("Host đích MQTT không hợp lệ.")
    host = target_host.strip()
    if (
        not host
        or not host.isascii()
        or _contains_control_chars(host)
        or any(ch in host for ch in (" ", "\t", "/", "@"))
    ):
        raise MQTTProxyConfigError("Host đích MQTT chứa ký tự không hợp lệ.")
    if (
        isinstance(target_port, bool)
        or not isinstance(target_port, int)
        or not (1 <= target_port <= 65535)
    ):
        raise MQTTProxyConfigError("Cổng đích MQTT không hợp lệ.")
    return host, target_port


def _recv_exact(
    sock: socket.socket, size: int, *, proto: str
) -> bytes:  # Đọc đủ số byte hoặc báo proxy đóng sớm.
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise MQTTProxyError(
                f"Proxy {proto} đóng kết nối trước khi hoàn tất handshake.",
                reason="network",
            )
        buf.extend(chunk)
    return bytes(buf)


def _read_http_connect_headers(sock: socket.socket) -> bytes:  # Đọc header của CONNECT.
    """Đọc từng byte tới hết header để không đọc lố vào luồng TLS phía sau."""
    buf = bytearray()
    while not buf.endswith(b"\r\n\r\n"):
        chunk = sock.recv(1)
        if not chunk:
            raise MQTTProxyError(
                "Proxy HTTP đóng kết nối trước khi hoàn tất HTTP CONNECT.",
                reason="network",
            )
        buf.extend(chunk)
        if len(buf) > _MAX_HTTP_PROXY_HEADER_BYTES:
            raise MQTTProxyError(
                "Header phản hồi HTTP CONNECT từ proxy vượt quá giới hạn cho phép.",
                reason="network",
            )
    return bytes(buf)


def _tunnel_http_connect(
    sock: socket.socket,
    target_host: str,
    target_port: int,
    spec: MQTTProxySpec,
) -> None:  # Mở đường hầm HTTP CONNECT đến máy đích.
    authority = (
        f"[{target_host}]:{target_port}"
        if ":" in target_host and not target_host.startswith("[")
        else f"{target_host}:{target_port}"
    )
    lines = [
        f"CONNECT {authority} HTTP/1.1",
        f"Host: {authority}",
        "Proxy-Connection: keep-alive",
    ]
    if spec.username is not None:
        raw_credentials = f"{spec.username}:{spec.password or ''}".encode("utf-8")
        encoded = base64.b64encode(raw_credentials).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {encoded}")
    request_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    sock.sendall(request_bytes)

    raw_headers = _read_http_connect_headers(sock)
    status_line = raw_headers.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status_line.split(" ", 2)
    if len(parts) < 2 or not parts[0].upper().startswith("HTTP/1."):
        raise MQTTProxyError(
            "Proxy HTTP trả về dòng trạng thái CONNECT không hợp lệ.",
            reason="network",
        )
    try:
        status_code = int(parts[1])
    except ValueError:
        raise MQTTProxyError(
            "Proxy HTTP trả về mã trạng thái CONNECT không hợp lệ.",
            reason="network",
        ) from None

    if status_code == 407:
        raise MQTTProxyError(
            "Proxy HTTP từ chối xác thực (HTTP 407).",
            reason="configuration",
        )
    if status_code != 200:
        raise MQTTProxyError(
            f"Proxy HTTP từ chối thiết lập đường hầm CONNECT (HTTP {status_code}).",
            reason="network",
        )


def _tunnel_socks5(
    sock: socket.socket,
    target_host: str,
    target_port: int,
    spec: MQTTProxySpec,
) -> None:  # Thỏa thuận xác thực và kết nối qua SOCKS5.
    has_auth = spec.username is not None
    greeting = b"\x05\x02\x00\x02" if has_auth else b"\x05\x01\x00"
    sock.sendall(greeting)
    version, method = _recv_exact(sock, 2, proto="SOCKS5")
    if version != 5:
        raise MQTTProxyError(
            "Proxy không phản hồi đúng giao thức SOCKS5.",
            reason="network",
        )
    if method == 0xFF:
        raise MQTTProxyError(
            "Proxy SOCKS5 không chấp nhận phương thức xác thực đã đề xuất.",
            reason="configuration",
        )
    if method == 0x02:
        if not has_auth or spec.username is None:
            raise MQTTProxyError(
                "Proxy SOCKS5 yêu cầu xác thực username/password.",
                reason="configuration",
            )
        user_bytes = spec.username.encode("utf-8")
        pass_bytes = (spec.password or "").encode("utf-8")
        sock.sendall(
            b"\x01"
            + bytes([len(user_bytes)])
            + user_bytes
            + bytes([len(pass_bytes)])
            + pass_bytes
        )
        auth_version, auth_status = _recv_exact(sock, 2, proto="SOCKS5")
        if auth_version != 1 or auth_status != 0:
            raise MQTTProxyError(
                "Proxy SOCKS5 từ chối thông tin xác thực.",
                reason="configuration",
            )
    elif method != 0x00:
        raise MQTTProxyError(
            f"Proxy SOCKS5 chọn phương thức xác thực không hỗ trợ ({method}).",
            reason="configuration",
        )

    # Dùng ATYP=0x03 (remote DNS) cho hostname để tránh rò DNS nội bộ.
    addr_payload: bytes
    try:
        ip_obj = ipaddress.ip_address(target_host)
    except ValueError:
        host_bytes = target_host.encode("ascii")
        if len(host_bytes) > 255:
            raise MQTTProxyConfigError(
                "Tên miền đích MQTT vượt quá 255 byte."
            ) from None
        addr_payload = b"\x03" + bytes([len(host_bytes)]) + host_bytes
    else:
        if isinstance(ip_obj, ipaddress.IPv4Address):
            addr_payload = b"\x01" + ip_obj.packed
        else:
            addr_payload = b"\x04" + ip_obj.packed

    request = b"\x05\x01\x00" + addr_payload + target_port.to_bytes(2, "big")
    sock.sendall(request)

    rep_version, reply_code, _reserved, atyp = _recv_exact(sock, 4, proto="SOCKS5")
    if rep_version != 5:
        raise MQTTProxyError(
            "Proxy SOCKS5 trả về phiên bản phản hồi không hợp lệ.",
            reason="network",
        )
    if atyp == 0x01:
        _recv_exact(sock, 6, proto="SOCKS5")
    elif atyp == 0x03:
        domain_len = _recv_exact(sock, 1, proto="SOCKS5")[0]
        _recv_exact(sock, domain_len + 2, proto="SOCKS5")
    elif atyp == 0x04:
        _recv_exact(sock, 18, proto="SOCKS5")
    else:
        raise MQTTProxyError(
            f"Proxy SOCKS5 trả về kiểu địa chỉ BND.ADDR không hợp lệ ({atyp}).",
            reason="network",
        )

    if reply_code != 0:
        raise MQTTProxyError(
            f"Proxy SOCKS5 từ chối kết nối đích (mã {reply_code}).",
            reason="network",
        )


def open_proxied_socket(
    target_host: str,
    target_port: int,
    spec: MQTTProxySpec,
    *,
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:  # Mở socket qua proxy và đóng nếu gặp lỗi.
    """Mở socket TCP tới target qua HTTP CONNECT hoặc SOCKS5 (fail-closed)."""
    host, port = _validate_target(target_host, target_port)
    bind_source = (
        source_address
        if source_address is not None and (source_address[0] or source_address[1])
        else None
    )
    sock = socket.create_connection(
        (spec.host, spec.port),
        timeout=timeout,
        source_address=bind_source,
    )
    try:
        if timeout is not None:
            sock.settimeout(timeout)
        if spec.scheme == "http":
            _tunnel_http_connect(sock, host, port, spec)
        elif spec.scheme == "socks5":
            _tunnel_socks5(sock, host, port, spec)
        else:
            raise MQTTProxyConfigError(f"Scheme proxy không hỗ trợ: {spec.scheme}")
        return sock
    except BaseException:
        with contextlib.suppress(OSError):
            sock.close()
        raise


def _make_socket_factory(
    client: Any, spec: MQTTProxySpec
) -> Callable[[], socket.socket]:  # Tạo hàm mở socket qua proxy cho Paho.
    def _create_socket_connection() -> socket.socket:  # Mở socket theo cấu hình Paho.
        timeout = getattr(client, "_connect_timeout", None)
        bind_address = getattr(client, "_bind_address", "")
        bind_port = getattr(client, "_bind_port", 0)
        return open_proxied_socket(
            client._host,
            client._port,
            spec,
            timeout=timeout,
            source_address=(bind_address, bind_port),
        )

    return _create_socket_connection


def configure_mqtt_proxy(
    client: Any, proxy: str | None
) -> MQTTProxySpec | None:  # Gắn proxy nếu Paho hỗ trợ thay cách mở socket.
    """Gắn đường hầm proxy vào paho-mqtt Client; fail-closed nếu không hỗ trợ."""
    spec = parse_mqtt_proxy(proxy)
    if spec is None:
        return None
    if not hasattr(client, "_create_socket_connection"):
        raise MQTTProxyConfigError(
            "Phiên bản paho-mqtt không hỗ trợ gắn socket proxy an toàn."
        )
    client._create_socket_connection = _make_socket_factory(client, spec)
    client._fbchat_proxy = spec.redacted_url
    return spec
