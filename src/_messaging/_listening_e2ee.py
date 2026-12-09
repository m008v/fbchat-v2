"""
fbchat-v2 :: _listening_e2ee.py
================================

Lắng nghe tin nhắn Facebook Messenger có giải mã E2EE (Secret Conversations /
Labyrinth) bằng cách giao tiếp với binary Go `fbchat-bridge-e2ee` qua
stdin/stdout (line-delimited JSON-RPC).

Ưu điểm so với phiên bản ctypes/dll:
- Không cần thư mục `meta-messenger.js/` tồn tại trong workspace.
- Không cần load shared library bằng ctypes (an toàn hơn — bridge crash không
  kéo Python crash theo).
- Bridge có thể được phân phối dưới dạng .exe đơn lẻ.

Cách build binary (1 lần):
    cd fbchat-v2/bridge-e2ee
    git clone https://github.com/mautrix/meta.git ./meta
    go mod tidy
    go build -ldflags="-s -w" -o ../build/fbchat-bridge-e2ee.exe .

Override đường dẫn binary bằng env: FBCHAT_E2EE_BIN=/path/to/binary

Tại sao không pure Python?
--------------------------
Giải mã E2EE Messenger cần Signal Protocol (Curve25519, Double Ratchet, Sender
Keys, AES-GCM, HKDF, Noise XX) + giao thức nội bộ Meta (Labyrinth /
Lightspeed). Tổng cộng ~100k LOC Go đã được audit, không có lib Python tương
đương. Tự re-implement = rủi ro bảo mật cao + bảo trì không nổi khi Meta đổi
giao thức.

Author: MinhHuyDev
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, Any, Optional, TypeGuard, TypeVar
from urllib.parse import unquote, urlparse

import httpx

from _core import __version__ as _PACKAGE_VERSION
from _core._console import safe_print as _safe_print
from _core._http import current_account_transport, normalize_proxy
from _core._metrics import BotMetrics
from _core._transport import AccountTransport
from _core._utils import parse_cookie_string
from _messaging._bridge_checksums import BRIDGE_RELEASE_VERSION, BRIDGE_SHA256

if TYPE_CHECKING:
    from _messaging._bridge_actions import BridgeActions
from _messaging._reconnect import (
    ConnectionStateTracker,
    ReconnectPolicy,
    classify_connection_error,
    finish_listener_worker,
)

# ---------------------------------------------------------------------------
# Binary discovery
# ---------------------------------------------------------------------------


_MAX_BRIDGE_SIZE = 200 * 1024 * 1024
_MAX_BRIDGE_MANIFEST_SIZE = 16 * 1024
_RELEASE_VERSION_PATTERN = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]*")
_TRUSTED_DOWNLOAD_HOSTS = {
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
_SOURCE_BRIDGE_MODULE_FILES = (
    "go.mod",
    "go.sum",
    "meta/go.mod",
    "meta/go.sum",
)
_SOURCE_BRIDGE_EMBED_PATTERNS = (
    "meta/pkg/metadb/*.sql",
    "meta/pkg/connector/example-config.yaml",
    "meta/pkg/messagix/bloks/minify.json",
    "meta/pkg/messagix/bloks/debug_captcha.png",
    "meta/pkg/messagix/bloks/debug_captcha.ogg",
)
_BRIDGE_PROTOCOL_VERSION = 1
_BRIDGE_REQUIRED_CAPABILITIES = frozenset(
    {"newClient", "connect", "connectE2EE", "isConnected", "events"}
)
_MESSAGE_SEND_METHODS = frozenset(
    {
        "sendMessage",
        "sendImage",
        "sendFile",
        "sendE2EEMessage",
        "sendE2EESticker",
        "sendE2EEVideo",
        "sendE2EEDocument",
        "sendE2EEAudio",
        "sendE2EEImage",
    }
)
_BRIDGE_STATE_EVENT = "__bridge_state__"
_BRIDGE_RELEASE_REPOSITORY = "m008v/fbchat-v2"
DELIVERY_STATUS_UNKNOWN = "unknown"
_T = TypeVar("_T")

_BRIDGE_REDACTED = "<redacted>"
_BRIDGE_COOKIE_PATTERN = re.compile(
    r"(?i)\b(c_user|xs|fr|datr|sb|presence|access_token)=([^;\s]+)"
)
_BRIDGE_JID_PATTERN = re.compile(
    r"\b[0-9]{5,}:[0-9]+@[A-Za-z0-9._-]+\b|\b[0-9]{5,}@[A-Za-z0-9._-]+\b"
)
_BRIDGE_LONG_ID_PATTERN = re.compile(r"\b[0-9]{7,}\b")
_BRIDGE_UUID_PATTERN = re.compile(
    r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b"
)
_BRIDGE_URL_QUERY_PATTERN = re.compile(r"(https?://[^\s?\"']+)\?[^\s\"']+")
_BRIDGE_PROXY_CREDENTIALS_PATTERN = re.compile(
    r"(?i)((?:https?|socks5)://)[^/\s@\"']+@"
)
_BRIDGE_SENSITIVE_KV_PATTERN = re.compile(
    r"(?i)([\"']?(?:cookie|cookies|cookieFacebook|access_token|token|secret|"
    r"authorization|id|(?!(?:database_id|stream_id)\b)[A-Za-z][A-Za-z0-9_-]*id|"
    r"fbid|facebook_id|user_id|sender_id|thread_id|message_id|"
    r"chat_jid|sender_jid|jid|device_id|registration_id|epoch_id|session_id|"
    r"name|thread_name|threadname|sender_name|sendername|user_name|username|"
    r"display_name|displayname|url|image_url|imageurl|profile_url|profileurl|"
    r"attachments|"
    r"cursor|new_cursor|current_cursor|last_applied_cursor|payload|body|text|"
    r"content|raw|request|response|data|val|value|config|configs|sync_params|"
    r"database|block_response|full_block|ptks|key|prekey|identity|identity_key|"
    r"signature|registration|routing_info)"
    r"[\"']?\s*[:=]\s*)([^,}\]]+)"
)
_BRIDGE_CONSOLE_SENSITIVE_FIELD_START_PATTERN = re.compile(
    r"\b((?:cookie|cookies|cookieFacebook|access_token|token|secret|"
    r"authorization|id|(?!(?:database_id|stream_id)\b)[A-Za-z][A-Za-z0-9_-]*id|"
    r"fbid|facebook_id|user_id|sender_id|thread_id|message_id|"
    r"chat_jid|sender_jid|jid|device_id|registration_id|epoch_id|session_id|"
    r"name|thread_name|threadname|sender_name|sendername|user_name|username|"
    r"display_name|displayname|url|image_url|imageurl|profile_url|profileurl|"
    r"attachments|"
    r"[A-Za-z0-9_-]*cursor[A-Za-z0-9_-]*|payload|body|text|content|raw|request|"
    r"response|data|val|value|config|configs|database|sync_params|block_response|"
    r"full_block|ptks|key|prekey|identity|identity_key|signature|registration|"
    r"routing_info))(\s*=\s*)",
    re.IGNORECASE,
)
_BRIDGE_DATABASE_ID_PATTERN = re.compile(r"\bdatabase_id=(-?\d+)\b")
_BRIDGE_XML_TAG_PATTERN = re.compile(r"</?[A-Za-z][^>]*>")


def _is_sensitive_bridge_log_key(key: str) -> bool:
    normalized = key.lower().replace("_", "").replace("-", "")
    if normalized.endswith("id") and normalized not in {"databaseid", "streamid"}:
        return True
    if any(
        marker in normalized
        for marker in (
            "cookie",
            "token",
            "secret",
            "password",
            "authorization",
            "proxy",
        )
    ):
        return True
    if "cursor" in normalized or "prekey" in normalized:
        return True
    return normalized in {
        "id",
        "fbid",
        "facebookid",
        "userid",
        "senderid",
        "threadid",
        "messageid",
        "chatjid",
        "senderjid",
        "jid",
        "deviceid",
        "registrationid",
        "epochid",
        "sessionid",
        "name",
        "threadname",
        "sendername",
        "username",
        "displayname",
        "url",
        "imageurl",
        "profileurl",
        "attachments",
        "payload",
        "body",
        "text",
        "content",
        "raw",
        "request",
        "response",
        "data",
        "val",
        "value",
        "config",
        "configs",
        "database",
        "syncparams",
        "blockresponse",
        "fullblock",
        "ptks",
        "key",
        "identity",
        "identitykey",
        "signature",
        "registration",
        "routinginfo",
    }


def _redact_bridge_log_value(value: Any, *, key: str | None = None) -> Any:
    if key is not None and _is_sensitive_bridge_log_key(key):
        return _BRIDGE_REDACTED
    if isinstance(value, dict):
        return {
            str(nested_key): _redact_bridge_log_value(nested_value, key=str(nested_key))
            for nested_key, nested_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_bridge_log_value(item) for item in value]
    if isinstance(value, str):
        return _redact_bridge_text_fallback(value)
    return value


def _redact_bridge_text_fallback(value: str) -> str:
    xml_tag = _BRIDGE_XML_TAG_PATTERN.search(value)
    if xml_tag is not None:
        return _BRIDGE_REDACTED
    value = _BRIDGE_COOKIE_PATTERN.sub(
        lambda match: f"{match.group(1)}={_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_URL_QUERY_PATTERN.sub(
        lambda match: f"{match.group(1)}?{_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_PROXY_CREDENTIALS_PATTERN.sub(
        lambda match: f"{match.group(1)}{_BRIDGE_REDACTED}@", value
    )
    sensitive_field = _BRIDGE_CONSOLE_SENSITIVE_FIELD_START_PATTERN.search(value)
    if sensitive_field is not None:
        database_id = _BRIDGE_DATABASE_ID_PATTERN.search(
            value, pos=sensitive_field.end()
        )
        safe_suffix = (
            f" database_id={database_id.group(1)}" if database_id is not None else ""
        )
        return (
            f"{value[: sensitive_field.start()]}{sensitive_field.group(1)}="
            f"{_BRIDGE_REDACTED}{safe_suffix}"
        )
    value = _BRIDGE_SENSITIVE_KV_PATTERN.sub(
        lambda match: f"{match.group(1)}{_BRIDGE_REDACTED}", value
    )
    value = _BRIDGE_JID_PATTERN.sub(_BRIDGE_REDACTED, value)
    value = _BRIDGE_UUID_PATTERN.sub(_BRIDGE_REDACTED, value)
    return _BRIDGE_LONG_ID_PATTERN.sub(_BRIDGE_REDACTED, value)


def _redact_bridge_text(value: object) -> str:
    text = str(value)
    try:
        decoded = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return _redact_bridge_text_fallback(text)
    return json.dumps(
        _redact_bridge_log_value(decoded),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _format_exception_chain(error: BaseException) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        detail = _redact_bridge_text(str(current))
        parts.append(
            f"{type(current).__name__}: {detail}" if detail else type(current).__name__
        )
        if current.__cause__ is not None:
            current = current.__cause__
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            current = None
    return " <- ".join(parts)


def _is_valid_bridge_event(event: object) -> TypeGuard[dict[str, Any]]:
    """Validate the JSON event contract before it reaches user callbacks."""
    if not isinstance(event, dict):
        return False
    event_type = event.get("type")
    timestamp = event.get("timestamp")
    data = event.get("data")
    return (
        isinstance(event_type, str)
        and bool(event_type)
        and "data" in event
        and (data is None or isinstance(data, dict))
        and type(timestamp) is int
        and timestamp >= 0
    )


def _binary_name() -> str:
    name = (
        "fbchat-bridge-e2ee.exe"
        if sys.platform.startswith("win")
        else "fbchat-bridge-e2ee"
    )
    return name


def _default_binary_path() -> Path:
    here = Path(__file__).resolve()
    project_root = here.parents[2]
    if _is_source_checkout():
        return project_root / "build" / _binary_name()
    return _bridge_cache_path()


def _bridge_cache_path() -> Path:
    version = _expected_package_version()
    if not _RELEASE_VERSION_PATTERN.fullmatch(version):
        raise RuntimeError("Phiên bản package không hợp lệ cho thư mục cache bridge.")
    if sys.platform.startswith("win"):
        cache_root = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    else:
        cache_root = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_root / "fbchat-v2" / "bridge" / f"v{version}" / _binary_name()


def _bridge_binary_for_use() -> tuple[Path, str]:
    override = os.environ.get("FBCHAT_E2EE_BIN")
    if override:
        return Path(override), "override"
    candidate = _default_binary_path()
    if _is_source_checkout():
        if candidate.exists():
            return candidate, "source"
        return _bridge_cache_path(), "cache"
    return candidate, "cache"


def _is_source_checkout() -> bool:
    return (Path(__file__).resolve().parents[2] / "pyproject.toml").is_file()


def _expected_package_version() -> str:
    """Resolve version from the checkout instead of stale installed metadata."""
    if _is_source_checkout():
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        match = re.search(
            r'^version\s*=\s*"([0-9A-Za-z][0-9A-Za-z._+-]*)"\s*$',
            pyproject.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        if match is None:
            raise RuntimeError("Không đọc được phiên bản bridge từ pyproject.toml.")
        return match.group(1)
    return _PACKAGE_VERSION


def _source_bridge_inputs() -> list[Path]:
    """Liệt kê source/asset có thể làm thay đổi bridge được build."""
    bridge_root = Path(__file__).resolve().parents[2] / "bridge-e2ee"
    inputs = {
        path
        for path in bridge_root.rglob("*.go")
        if path.is_file() and not path.name.endswith("_test.go")
    }
    for relative_path in _SOURCE_BRIDGE_MODULE_FILES:
        path = bridge_root / relative_path
        if path.is_file():
            inputs.add(path)
    for pattern in _SOURCE_BRIDGE_EMBED_PATTERNS:
        inputs.update(path for path in bridge_root.glob(pattern) if path.is_file())
    return sorted(inputs)


def _source_bridge_is_stale(binary: Path) -> bool:
    """So mtime để chặn source checkout vô tình chạy build cũ."""
    binary_mtime = binary.stat().st_mtime_ns
    source_inputs = _source_bridge_inputs()
    if not source_inputs:
        return True
    for source_path in source_inputs:
        try:
            if source_path.stat().st_mtime_ns > binary_mtime:
                return True
        except FileNotFoundError:
            # File bị đổi/xóa đồng thời; coi build là cũ để fail closed.
            return True
    return False


def _release_version_and_digest(binary_name: str) -> tuple[str, str]:
    package_version = (
        _PACKAGE_VERSION if BRIDGE_RELEASE_VERSION else _expected_package_version()
    )
    release_version = BRIDGE_RELEASE_VERSION or package_version
    if not _RELEASE_VERSION_PATTERN.fullmatch(release_version):
        raise RuntimeError("Phiên bản package không hợp lệ để tải bridge an toàn.")
    if BRIDGE_RELEASE_VERSION and BRIDGE_RELEASE_VERSION != package_version:
        raise RuntimeError(
            "Bảng checksum bridge không khớp phiên bản package đang cài đặt."
        )

    expected_sha256 = _normalize_bridge_digest(
        os.environ.get("FBCHAT_E2EE_SHA256") or BRIDGE_SHA256.get(binary_name) or ""
    )
    return release_version, expected_sha256


def _normalize_bridge_digest(value: str) -> str:
    expected_sha256 = value.strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise RuntimeError(
            "Thiếu checksum SHA-256 tin cậy cho bridge. Hãy tự build, đặt "
            "FBCHAT_E2EE_BIN hoặc cung cấp FBCHAT_E2EE_SHA256 từ nguồn độc lập."
        )
    return expected_sha256


def _validate_https_download_url(url: str) -> None:
    parsed_url = urlparse(url)
    hostname = (parsed_url.hostname or "").lower()
    try:
        port = parsed_url.port
    except ValueError as error:
        raise RuntimeError("Release trả về URL tải bridge không hợp lệ.") from error
    if (
        parsed_url.scheme != "https"
        or hostname not in _TRUSTED_DOWNLOAD_HOSTS
        or port not in (None, 443)
        or parsed_url.username is not None
        or parsed_url.password is not None
    ):
        raise RuntimeError("Release trả về URL tải bridge không hợp lệ.")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(64 * 1024), b""):
            total += len(chunk)
            if total > _MAX_BRIDGE_SIZE:
                raise RuntimeError("Bridge vượt quá giới hạn 200 MiB.")
            digest.update(chunk)
    if total == 0:
        raise RuntimeError("Bridge rỗng.")
    return digest.hexdigest()


def _platform_bridge_asset() -> tuple[str, str]:
    import platform
    import sysconfig

    system = platform.system().lower()
    machine = platform.machine().strip().lower()
    if system == "windows" and not machine:
        machine = sysconfig.get_platform().lower().removeprefix("win-")
    if system not in {"darwin", "linux", "windows"}:
        raise RuntimeError(f"Hệ điều hành không được hỗ trợ để tự động tải: {system}")
    architecture = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine)
    if architecture is None:
        raise RuntimeError(f"Kiến trúc không được hỗ trợ để tự động tải: {machine}")
    if system == "windows" and architecture == "arm64":
        raise RuntimeError("Windows ARM64 không có sẵn prebuilt binary. Hãy tự build.")

    goos = system
    goarch = architecture
    binary_name = f"fbchat-bridge-e2ee-{goos}-{goarch}"
    if goos == "windows":
        binary_name += ".exe"
    return binary_name, goos


def _verify_bridge_checksum(path: Path, *, explicit_binary: bool = False) -> None:
    configured = os.environ.get("FBCHAT_E2EE_SHA256") if explicit_binary else None
    if configured:
        expected_sha256 = _normalize_bridge_digest(configured)
    else:
        binary_name, _ = _platform_bridge_asset()
        _, expected_sha256 = _release_version_and_digest(binary_name)
    if not hmac.compare_digest(_sha256_file(path), expected_sha256):
        raise RuntimeError("Checksum SHA-256 của bridge không khớp checksum tin cậy.")


def _verify_managed_binary(path: Path) -> None:
    import stat

    _verify_bridge_checksum(path)
    if os.name != "nt":
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)


def _release_asset(
    assets: object, release_tag: str, name: str
) -> tuple[str, str | None]:
    if not isinstance(assets, list):
        raise RuntimeError("GitHub API trả về danh sách asset không hợp lệ.")
    matches = [
        asset
        for asset in assets
        if isinstance(asset, dict) and asset.get("name") == name
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Cần đúng một asset {name} trên release {release_tag}.")
    asset = matches[0]
    download_url = asset.get("browser_download_url")
    if not isinstance(download_url, str):
        raise RuntimeError(f"Thiếu URL tải asset {name}.")
    _validate_https_download_url(download_url)
    parsed_url = urlparse(download_url)
    expected_path = (
        f"/{_BRIDGE_RELEASE_REPOSITORY}/releases/download/{release_tag}/{name}"
    )
    if parsed_url.hostname != "github.com" or unquote(parsed_url.path) != expected_path:
        raise RuntimeError("GitHub API trả về asset ngoài release đã pin.")
    github_digest = asset.get("digest")
    return download_url, str(github_digest) if github_digest else None


def _verify_release_manifest(url: str, binary_name: str, expected_sha256: str) -> None:
    manifest = bytearray()
    with httpx.stream("GET", url, timeout=10, follow_redirects=True) as response:
        response.raise_for_status()
        for redirect in [*response.history, response]:
            _validate_https_download_url(str(redirect.url))
        for chunk in response.iter_bytes(chunk_size=4096):
            manifest.extend(chunk)
            if len(manifest) > _MAX_BRIDGE_MANIFEST_SIZE:
                raise RuntimeError("SHA256SUMS vượt giới hạn 16 KiB.")
    try:
        lines = manifest.decode("ascii").splitlines()
    except UnicodeDecodeError:
        raise RuntimeError("SHA256SUMS phải dùng bảng mã ASCII.") from None

    digests: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](\S+)", line)
        if match is None:
            raise RuntimeError("SHA256SUMS có dòng sai định dạng.")
        digest, name = match.groups()
        if name in digests:
            raise RuntimeError("SHA256SUMS có tên asset trùng.")
        digests[name] = digest.lower()
    if not hmac.compare_digest(digests.get(binary_name, ""), expected_sha256):
        raise RuntimeError("SHA256SUMS không khớp checksum tin cậy của bridge.")


def _download_bridge(target_path: Path, *, verify_manifest: bool = False) -> None:
    import logging
    import stat

    logger = logging.getLogger("fbchat")
    binary_name, goos = _platform_bridge_asset()
    release_version, expected_sha256 = _release_version_and_digest(binary_name)

    logger.info(
        "Đang tải bridge E2EE %s từ release v%s...",
        binary_name,
        release_version,
    )

    release_tag = f"v{release_version}"
    api_url = (
        f"https://api.github.com/repos/{_BRIDGE_RELEASE_REPOSITORY}/releases/tags/"
        f"{release_tag}"
    )
    temporary_path: Path | None = None
    try:
        resp = httpx.get(api_url, timeout=10, follow_redirects=True)
        resp.raise_for_status()
        for redirect in [*getattr(resp, "history", []), resp]:
            _validate_https_download_url(str(redirect.url))
        release_payload = resp.json()
        if (
            not isinstance(release_payload, dict)
            or release_payload.get("tag_name") != release_tag
        ):
            raise RuntimeError("GitHub API trả về release tag không khớp package.")
        assets = release_payload.get("assets")
        download_url, github_digest = _release_asset(assets, release_tag, binary_name)
        if github_digest:
            github_sha256 = github_digest.lower().removeprefix("sha256:")
            if not hmac.compare_digest(github_sha256, expected_sha256):
                raise RuntimeError(
                    "Digest trên GitHub Release không khớp checksum trong package."
                )
        if verify_manifest:
            manifest_url, _ = _release_asset(assets, release_tag, "SHA256SUMS")
            _verify_release_manifest(manifest_url, binary_name, expected_sha256)

        target_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(target_path.parent, 0o700)

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target_path.name}.",
            suffix=".download",
            dir=target_path.parent,
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)

        digest = hashlib.sha256()
        downloaded = 0
        with httpx.stream(
            "GET", download_url, timeout=60, follow_redirects=True
        ) as response:
            response.raise_for_status()
            for redirect in [*response.history, response]:
                _validate_https_download_url(str(redirect.url))
            try:
                declared_size = int(response.headers.get("content-length", "0") or 0)
            except (TypeError, ValueError) as error:
                raise RuntimeError("Content-Length của bridge không hợp lệ.") from error
            if declared_size < 0 or declared_size > _MAX_BRIDGE_SIZE:
                raise RuntimeError("Bridge vượt quá giới hạn tải 200 MiB.")
            with temporary_path.open("wb") as file_handle:
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    downloaded += len(chunk)
                    if downloaded > _MAX_BRIDGE_SIZE:
                        raise RuntimeError("Bridge vượt quá giới hạn tải 200 MiB.")
                    digest.update(chunk)
                    file_handle.write(chunk)
                file_handle.flush()
                os.fsync(file_handle.fileno())

        if downloaded == 0:
            raise RuntimeError("Bridge tải về rỗng.")
        if declared_size and downloaded != declared_size:
            raise RuntimeError("Kích thước bridge tải về không khớp Content-Length.")
        if not hmac.compare_digest(digest.hexdigest(), expected_sha256):
            raise RuntimeError("Checksum SHA-256 của bridge không khớp package.")

        if goos != "windows":
            os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        temporary_path.replace(target_path)
        if os.name != "nt":
            directory_fd = os.open(target_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

        logger.info(f"Đã tải thành công bridge E2EE vào {target_path}")
    except httpx.HTTPStatusError as error:
        raise RuntimeError(
            f"GitHub trả HTTP {error.response.status_code} khi tải bridge."
        ) from None
    except httpx.HTTPError as error:
        raise RuntimeError(
            f"Lỗi kết nối khi tải bridge ({type(error).__name__})."
        ) from None
    except Exception as error:
        raise RuntimeError(f"Lỗi khi tải tự động bridge E2EE: {error}") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _resolve_binary() -> Path:
    candidate, source = _bridge_binary_for_use()
    if candidate.exists() and source == "source" and _source_bridge_is_stale(candidate):
        raise RuntimeError(
            f"Bridge E2EE tại {candidate} cũ hơn mã nguồn. Dừng bot và build lại: "
            f"cd bridge-e2ee && go build -trimpath -o ../build/{candidate.name} ."
        )
    if candidate.exists() and source == "cache":
        try:
            _verify_managed_binary(candidate)
        except Exception as error:
            import logging

            logging.getLogger("fbchat").warning(
                "Bridge cache không hợp lệ, sẽ tải lại: %s", error
            )
            candidate.unlink()
    if not candidate.exists():
        if source == "override":
            raise FileNotFoundError(
                f"Không tìm thấy bridge binary tại {candidate} (do FBCHAT_E2EE_BIN chỉ định)."
            )
        import logging

        logger = logging.getLogger("fbchat")
        logger.info(f"Không tìm thấy bridge tại {candidate}, tiến hành tải tự động...")
        try:
            _download_bridge(candidate)
        except Exception as e:
            raise FileNotFoundError(
                f"{e}\n"
                f"Vui lòng tự build: cd fbchat-v2/bridge-e2ee && go build -o ../build/{candidate.name} .\n"
                "Hoặc đặt FBCHAT_E2EE_BIN; source checkout chỉ tự tải khi có "
                "FBCHAT_E2EE_SHA256 tin cậy."
            ) from e
    return candidate


# ---------------------------------------------------------------------------
# Subprocess RPC client
# ---------------------------------------------------------------------------


class BridgeError(RuntimeError):
    """Bridge trả về `ok:false` hoặc lỗi truyền tải."""


class _BridgeConnectionError(BridgeError):
    """Lỗi kết nối đã chuẩn hóa; không mang raw payload từ bridge."""

    def __init__(
        self,
        failure_code: str,
        *,
        retryable: bool | None = None,
        permanent: bool = False,
    ) -> None:
        self.failure_code = failure_code
        self.retryable = retryable
        self.permanent = permanent
        super().__init__(f"bridge connection failed ({failure_code})")


_FAILURE_CLASS_BY_CODE = {
    "network_disconnected": "network",
    "connection_failed": "network",
    "auth_failed": "auth_required",
    "checkpoint_required": "auth_required",
    "config_invalid": "configuration",
    "device_state_invalid": "configuration",
    "device_state_lost": "device_state_lost",
    "protocol_error": "protocol",
}
_SAFE_BRIDGE_FAILURE_CODES = frozenset(
    {*_FAILURE_CLASS_BY_CODE, "cancelled", "unknown"}
)
_TERMINAL_CONNECTION_ERRORS = frozenset(
    {"auth_required", "configuration", "protocol", "device_state_lost"}
)


def _classify_bridge_connection_error(error: BaseException) -> str:
    """Phân loại theo safe code trước, rồi mới dùng classifier dùng chung."""
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        failure_code = getattr(current, "failure_code", None)
        if isinstance(failure_code, str):
            classified = _FAILURE_CLASS_BY_CODE.get(failure_code)
            if classified in _TERMINAL_CONNECTION_ERRORS:
                return classified
            if (
                getattr(current, "permanent", False) is True
                or getattr(current, "retryable", None) is False
            ):
                return "unknown"
            if classified is not None:
                return classified
        explicit_cause = getattr(current, "cause", None)
        current = (
            current.__cause__
            or (explicit_cause if isinstance(explicit_cause, BaseException) else None)
            or current.__context__
        )
    return classify_connection_error(error)


class BridgeStartupError(BridgeError):
    """Một phase startup thất bại; exception gốc nằm trong ``__cause__``."""

    def __init__(self, phase: str, cause: BaseException) -> None:
        self.phase = phase
        self.cause = cause
        self.cause_type = type(cause).__name__
        detail = _redact_bridge_text(str(cause))
        suffix = f": {detail}" if detail else ""
        super().__init__(
            f"bridge startup phase '{phase}' failed ({self.cause_type}){suffix}"
        )


@dataclass(slots=True)
class _WriteRequest:
    line: bytes
    result: Queue[BaseException | None]
    cancelled: threading.Event


@dataclass(frozen=True, slots=True)
class _BridgeHealth:
    healthy: bool
    connected: bool = False
    e2ee_connected: bool = False
    native_reconnecting: bool = False
    failure_code: str = ""
    retryable: bool | None = None
    permanent: bool = False


class _BridgeProcess:
    """RPC client cho fbchat-bridge-e2ee.

    - Một luồng đọc stdout, phân phối response theo `id` về caller hoặc đẩy
      event vào `events` queue.
    - `call(method, params)` block tới khi nhận response.
    - Watchdog kiểm tra RPC và transport, rồi respawn theo generation khi bridge
      crash, treo hoặc mất kết nối quá lâu.
    """

    MAX_RETRIES: int = 5
    BASE_BACKOFF: float = 2.0
    HEALTH_INTERVAL: float = 5.0
    HEALTH_RPC_TIMEOUT: float = 5.0
    UNHEALTHY_CHECK_LIMIT: int = 3
    STABLE_UPTIME: float = 60.0
    CONTRACT_TIMEOUT: float = 5.0
    NEW_CLIENT_TIMEOUT: float = 30.0
    REGULAR_CONNECT_TIMEOUT: float = 120.0
    REGULAR_READY_TIMEOUT: float = 90.0
    E2EE_CONNECT_TIMEOUT: float = 60.0
    E2EE_READY_TIMEOUT: float = 60.0
    STARTUP_TIMEOUT_MARGIN: float = 30.0
    CONNECTION_POLL_INTERVAL: float = 0.25
    CLOSE_WRITE_LOCK_TIMEOUT: float = 0.1
    CLOSE_GRACEFUL_TIMEOUT: float = 1.0
    MAX_RPC_REQUEST_BYTES: int = 150 * 1024 * 1024
    MAX_EVENT_QUEUE_SIZE: int = 1000
    MAX_STDERR_LINE_BYTES: int = 64 * 1024
    STDERR_READ_CHUNK_BYTES: int = 4 * 1024
    _account_transport: AccountTransport | None = None
    _metrics: BotMetrics | None = None
    _send_permitted: Callable[[], bool] | None = None

    def __init__(
        self,
        binary: Path,
        *,
        log_stderr: bool = False,
        command: Sequence[str] | None = None,
        reconnect_policy: ReconnectPolicy | None = None,
    ) -> None:
        self.events: Queue[dict[str, Any]] = Queue(maxsize=self.MAX_EVENT_QUEUE_SIZE)
        self._event_queue_lock = threading.Lock()
        self._dropped_event_count = 0
        self._next_id = itertools.count(1)
        self._pending: dict[int, tuple[int, Queue[dict[str, Any]]]] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._rpc_condition = threading.Condition()
        self._active_rpc_calls = 0
        self._health_probe_active = False
        self._timed_out_generation: int | None = None
        self._recovery_owner: int | None = None
        self._recovery_depth = 0
        self._closed = False
        self._stop_event = threading.Event()
        self._binary = binary
        self._command = tuple(command) if command is not None else (str(binary),)
        if not self._command:
            raise ValueError("bridge command must not be empty")
        self._log_stderr = log_stderr
        self._generation = 0
        self._proc: subprocess.Popen[bytes]
        self._reader: threading.Thread
        self._stderr_thread: threading.Thread
        self._writer: threading.Thread
        self._writer_queue: Queue[_WriteRequest | None]
        self._watchdog_thread: threading.Thread | None = None
        self._connect_cfg: dict[str, Any] = {}
        self._enable_e2ee = True
        self._reconnect_policy = reconnect_policy
        self._client_initialized = False
        self._new_client_started = False
        self._memory_only_e2ee = False
        self._account_transport = current_account_transport()

        self._spawn()

    @property
    def dropped_event_count(self) -> int:
        """Số event cũ đã bị loại để giữ queue bridge có giới hạn."""
        with self._event_queue_lock:
            return self._dropped_event_count

    def _enqueue_event(self, event: dict[str, Any]) -> None:
        """Không block reader RPC; khi đầy, loại event cũ nhất.

        Drop-oldest giữ state/event mới nhất và tránh deadlock response RPC.
        Counter cùng log lũy thừa hai tạo telemetry mà không lộ payload hoặc
        tự biến một đợt event storm thành log storm.
        """
        if self._account_transport is not None and event.get("type") == "disconnected":
            data = event.get("data")
            if isinstance(data, dict) and data.get("failureCode") in (
                "auth_failed",
                "checkpoint_required",
            ):
                self._account_transport._require_auth()
        dropped = False
        with self._event_queue_lock:
            while True:
                try:
                    self.events.put_nowait(event)
                    break
                except Full:
                    try:
                        self.events.get_nowait()
                    except Empty:
                        continue
                    self._dropped_event_count += 1
                    dropped = True
            dropped_count = self._dropped_event_count

        if dropped and self._metrics is not None:
            self._metrics._dropped_event()
        if dropped and dropped_count & (dropped_count - 1) == 0:
            _safe_print(
                "[bridge] event queue full; dropped "
                f"{dropped_count} oldest event(s) (payload hidden)",
                file=sys.stderr,
            )

    def _spawn(self) -> int:
        """Spawn một generation mới và gắn reader vào đúng process đó."""
        proc: subprocess.Popen[bytes] | None = None
        started_threads: list[threading.Thread] = []
        try:
            with self._state_lock:
                if self._closed or self._stop_event.is_set():
                    raise BridgeError("bridge process is closing")
                proc = subprocess.Popen(
                    list(self._command),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                if self._stop_event.is_set():
                    raise BridgeError("bridge process is closing")

                self._generation += 1
                generation = self._generation
                with self._rpc_condition:
                    self._timed_out_generation = None
                self._proc = proc
                self._writer_queue = Queue()
                self._write_lock = threading.Lock()
                self._reader = threading.Thread(
                    target=self._read_loop,
                    args=(proc, generation, self._writer_queue),
                    daemon=True,
                    name=f"bridge-reader-{generation}",
                )
                self._stderr_thread = threading.Thread(
                    target=self._drain_stderr,
                    args=(proc,),
                    daemon=True,
                    name=f"bridge-stderr-{generation}",
                )
                self._writer = threading.Thread(
                    target=self._write_loop,
                    args=(proc, generation, self._writer_queue, self._write_lock),
                    daemon=True,
                    name=f"bridge-writer-{generation}",
                )
                self._reader.start()
                started_threads.append(self._reader)
                self._stderr_thread.start()
                started_threads.append(self._stderr_thread)
                self._writer.start()
                started_threads.append(self._writer)
                return generation
        except BaseException:
            # Popen đã thành công nhưng khởi tạo reader có thể vẫn lỗi (ví dụ
            # runtime từ chối tạo thread). Không được để subprocess mồ côi.
            if proc is not None:
                self._terminate_process(proc, graceful_timeout=0.0)
            for thread in started_threads:
                thread.join(timeout=1.0)
            raise

    # ------------------------------------------------------------------
    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        pending = bytearray()
        discarding = False
        while True:
            try:
                chunk = proc.stderr.read(self.STDERR_READ_CHUNK_BYTES)
            except (OSError, ValueError):
                # Đóng pipe trong shutdown có thể đánh thức reader bằng lỗi.
                if self._log_stderr and not self._stop_event.is_set():
                    _safe_print(
                        "[bridge stderr] read failed (details hidden)", file=sys.stderr
                    )
                return
            if not chunk:
                break
            if not self._log_stderr:
                continue

            start = 0
            while start < len(chunk):
                newline = chunk.find(b"\n", start)
                end = len(chunk) if newline < 0 else newline
                if not discarding:
                    if len(pending) + end - start > self.MAX_STDERR_LINE_BYTES:
                        pending.clear()
                        discarding = True
                        # Không log prefix/tail: secret có thể nằm qua ranh giới
                        # chunk hoặc là field của một JSON line chưa hoàn chỉnh.
                        _safe_print(
                            "[bridge stderr] discarded oversized log line "
                            "(content hidden)",
                            file=sys.stderr,
                        )
                    else:
                        pending.extend(chunk[start:end])
                if newline < 0:
                    break
                if not discarding:
                    self._log_stderr_line(pending)
                pending.clear()
                discarding = False
                start = newline + 1

        if pending and not discarding:
            self._log_stderr_line(pending)

    @staticmethod
    def _log_stderr_line(raw: bytearray) -> None:
        # Decode cả dòng để không làm hỏng UTF-8 bị chia giữa hai lần đọc.
        line = raw.decode("utf-8", errors="replace").rstrip()
        try:
            redacted = _redact_bridge_text(line)
        except RecursionError:
            # JSON lồng quá sâu vẫn có thể nhỏ hơn giới hạn byte của dòng.
            redacted = "discarded malformed log line (content hidden)"
        _safe_print(f"[bridge stderr] {redacted}", file=sys.stderr)

    @staticmethod
    def _fail_queued_writes(
        requests: Queue[_WriteRequest | None],
        error: BaseException,
    ) -> None:
        while True:
            try:
                queued = requests.get_nowait()
            except Empty:
                return
            if queued is not None and not queued.cancelled.is_set():
                queued.result.put(error)

    def _write_loop(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        requests: Queue[_WriteRequest | None],
        write_lock: threading.Lock,
    ) -> None:
        assert proc.stdin is not None
        while True:
            request = requests.get()
            if request is None:
                self._fail_queued_writes(
                    requests, BridgeError("bridge writer is closing")
                )
                return
            if request.cancelled.is_set():
                error = BridgeError("request cancelled before bridge write")
                self._taint_generation(proc, generation)
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            if self._stop_event.is_set() or not self._is_current_generation(
                proc, generation
            ):
                error = BridgeError("bridge generation changed before request write")
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            try:
                with write_lock:
                    if request.cancelled.is_set():
                        raise BridgeError("request cancelled before bridge write")
                    if self._stop_event.is_set() or not self._is_current_generation(
                        proc, generation
                    ):
                        raise BridgeError(
                            "bridge generation changed before request write"
                        )
                    remaining = memoryview(request.line)
                    while remaining:
                        if request.cancelled.is_set():
                            raise BridgeError("request cancelled during bridge write")
                        if self._stop_event.is_set() or not self._is_current_generation(
                            proc, generation
                        ):
                            raise BridgeError(
                                "bridge generation changed during request write"
                            )
                        written = proc.stdin.write(remaining)
                        if written is None or written <= 0:
                            raise BridgeError("bridge pipe accepted zero bytes")
                        remaining = remaining[written:]
                    proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError, BridgeError) as exc:
                error = (
                    exc
                    if isinstance(exc, BridgeError)
                    else BridgeError(f"write failed: {exc}")
                )
                self._taint_generation(proc, generation)
                request.result.put(error)
                self._fail_queued_writes(requests, error)
                return
            request.result.put(None)

    def _is_current_generation(
        self, proc: subprocess.Popen[bytes], generation: int
    ) -> bool:
        with self._state_lock:
            return self._proc is proc and self._generation == generation

    def _taint_generation(self, proc: subprocess.Popen[bytes], generation: int) -> None:
        """Fail-fast new RPCs after an uncertain write/response outcome."""
        with self._state_lock:
            if (
                self._proc is not proc
                or self._generation != generation
                or self._stop_event.is_set()
            ):
                return
            with self._rpc_condition:
                self._timed_out_generation = generation
                self._rpc_condition.notify_all()

    def _read_loop(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        writer_queue: Queue[_WriteRequest | None],
    ) -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    detail = (
                        _redact_bridge_text(f"{exc} :: {raw!r}")
                        if self._log_stderr
                        else "details hidden"
                    )
                    _safe_print(
                        f"[bridge] bad json ({len(raw)} bytes): {detail}",
                        file=sys.stderr,
                    )
                    continue

                if not isinstance(msg, dict):
                    detail = (
                        _redact_bridge_text(repr(msg))
                        if self._log_stderr
                        else "details hidden"
                    )
                    _safe_print(
                        f"[bridge] expected a JSON object: {detail}", file=sys.stderr
                    )
                    continue

                if "event" in msg:
                    event = msg.get("event")
                    if not _is_valid_bridge_event(event):
                        detail = (
                            _redact_bridge_text(repr(event))
                            if self._log_stderr
                            else "details hidden"
                        )
                        _safe_print(
                            f"[bridge] invalid event shape: {detail}", file=sys.stderr
                        )
                        continue
                    with self._state_lock:
                        if (
                            self._proc is proc
                            and self._generation == generation
                            and not self._stop_event.is_set()
                        ):
                            self._enqueue_event(event)
                    continue

                mid = msg.get("id")
                if type(mid) is not int:
                    continue
                with self._pending_lock:
                    pending = self._pending.get(mid)
                    if pending is not None and pending[0] == generation:
                        self._pending.pop(mid, None)
                    else:
                        pending = None
                if pending is not None:
                    pending[1].put(msg)
        except (OSError, ValueError) as exc:
            detail = (
                _redact_bridge_text(str(exc)) if self._log_stderr else "details hidden"
            )
            _safe_print(f"[bridge] stdout read failed: {detail}", file=sys.stderr)
        finally:
            self._mark_generation_exited(proc, generation, writer_queue)

    def _mark_generation_exited(
        self,
        proc: subprocess.Popen[bytes],
        generation: int,
        writer_queue: Queue[_WriteRequest | None],
    ) -> None:
        # Mỗi reader giữ queue của chính generation đó. Reader cũ tuyệt đối
        # không được lấy queue global rồi vô tình dừng writer generation mới.
        self._taint_generation(proc, generation)
        writer_queue.put(None)
        self._fail_pending_generation(generation, "bridge exited")
        with self._state_lock:
            if (
                self._proc is proc
                and self._generation == generation
                and not self._stop_event.is_set()
            ):
                self._enqueue_event(
                    {"type": "closed", "data": {"generation": generation}}
                )

    def _fail_pending_generation(self, generation: int, error: str) -> None:
        failed: list[Queue[dict[str, Any]]] = []
        with self._pending_lock:
            for request_id, (request_generation, queue) in list(self._pending.items()):
                if request_generation == generation:
                    self._pending.pop(request_id, None)
                    failed.append(queue)
        for queue in failed:
            queue.put({"ok": False, "error": error})

    def _snapshot_process(self) -> tuple[subprocess.Popen[bytes], int]:
        with self._state_lock:
            if self._closed or self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                raise BridgeError("bridge process is not running")
            return proc, generation

    def _begin_recovery_transaction(self) -> None:
        owner = threading.get_ident()
        with self._rpc_condition:
            while (
                (self._recovery_owner is not None and self._recovery_owner != owner)
                or self._health_probe_active
                or (self._recovery_owner is None and self._active_rpc_calls > 0)
            ) and not self._stop_event.is_set():
                self._rpc_condition.wait(timeout=0.1)
            if self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            self._recovery_owner = owner
            self._recovery_depth += 1

    def _end_recovery_transaction(self) -> None:
        owner = threading.get_ident()
        with self._rpc_condition:
            if self._recovery_owner != owner or self._recovery_depth <= 0:
                raise RuntimeError("bridge recovery transaction ownership mismatch")
            self._recovery_depth -= 1
            if self._recovery_depth == 0:
                self._recovery_owner = None
                self._rpc_condition.notify_all()

    # ------------------------------------------------------------------
    def call_blocking(
        self, method: str, params: Optional[dict] = None, timeout: float = 60.0
    ) -> dict[str, Any]:
        if timeout <= 0:
            raise ValueError("RPC timeout must be greater than zero")
        deadline = time.monotonic() + timeout
        caller = threading.get_ident()
        with self._rpc_condition:
            while (
                self._health_probe_active
                or (self._recovery_owner is not None and self._recovery_owner != caller)
            ) and not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeError(
                        f"{method} timed out waiting for bridge availability"
                    )
                self._rpc_condition.wait(timeout=min(0.1, remaining))
            if self._stop_event.is_set():
                raise BridgeError("bridge process is closing")
            if self._timed_out_generation is not None:
                raise BridgeError(
                    "bridge generation is recovering after an RPC timeout"
                )
            self._active_rpc_calls += 1
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BridgeError(f"{method} timed out waiting for bridge availability")
            if (
                self._send_permitted is not None
                and method in _MESSAGE_SEND_METHODS
                and not self._send_permitted()
            ):
                raise BridgeError("Account lease no longer permits sending")
            if self._account_transport is not None:
                self._account_transport._admit_bridge_rpc(method, params or {})
            started = time.monotonic()
            try:
                result = self._call_blocking_impl(method, params, remaining)
            except _BridgeConnectionError as error:
                if self._account_transport is not None and error.failure_code in (
                    "auth_failed",
                    "checkpoint_required",
                ):
                    self._account_transport._require_auth()
                raise
            finally:
                if self._metrics is not None:
                    self._metrics._rpc_finished(time.monotonic() - started)
            if (
                self._metrics is not None
                and method in _MESSAGE_SEND_METHODS
                and result.get("messageId")
                and result.get("deliveryStatus") != "unknown"
            ):
                self._metrics._sent_message()
            return result
        finally:
            with self._rpc_condition:
                self._active_rpc_calls -= 1
                self._rpc_condition.notify_all()

    def _call_blocking_impl(
        self, method: str, params: Optional[dict], timeout: float
    ) -> dict[str, Any]:
        if timeout <= 0:
            raise ValueError("RPC timeout must be greater than zero")
        deadline = time.monotonic() + timeout
        proc, generation = self._snapshot_process()

        rid = next(self._next_id)
        q: Queue[dict[str, Any]] = Queue(maxsize=1)
        with self._pending_lock:
            self._pending[rid] = (generation, q)

        payload = {"id": rid, "method": method, "params": params or {}}
        try:
            line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        except (TypeError, ValueError) as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method}: request is not JSON serializable") from exc
        if len(line) > self.MAX_RPC_REQUEST_BYTES:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method}: request exceeds the 150 MiB JSON-RPC limit")
        write_request = _WriteRequest(
            line=line,
            result=Queue(maxsize=1),
            cancelled=threading.Event(),
        )
        with self._state_lock:
            if (
                self._closed
                or self._stop_event.is_set()
                or self._proc is not proc
                or self._generation != generation
            ):
                with self._pending_lock:
                    self._pending.pop(rid, None)
                raise BridgeError("bridge generation changed before request write")
            # Enqueue cùng critical section với generation validation. Vì Queue
            # không bounded, put không block; close() chỉ có thể xếp sentinel
            # sau mọi request đã được chấp nhận.
            self._writer_queue.put(write_request)
        try:
            write_error = write_request.result.get(
                timeout=max(0.0, deadline - time.monotonic())
            )
        except Empty:
            self._taint_generation(proc, generation)
            write_request.cancelled.set()
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method} timed out after {timeout}s")
        if write_error is not None:
            with self._pending_lock:
                self._pending.pop(rid, None)
            if isinstance(write_error, BridgeError):
                raise write_error
            raise BridgeError(f"write failed: {write_error}") from write_error

        try:
            resp = q.get(timeout=max(0.0, deadline - time.monotonic()))
        except Empty:
            self._taint_generation(proc, generation)
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise BridgeError(f"{method} timed out after {timeout}s")

        response_ok = resp.get("ok")
        if response_ok is False:
            raw_error_code = resp.get("errorCode")
            if isinstance(raw_error_code, str):
                error_code = (
                    raw_error_code
                    if raw_error_code in _SAFE_BRIDGE_FAILURE_CODES
                    else "unknown"
                )
                retryable = resp.get("retryable")
                raise _BridgeConnectionError(
                    error_code,
                    retryable=retryable if isinstance(retryable, bool) else None,
                    permanent=retryable is False,
                )
            error = resp.get("error")
            detail = error if isinstance(error, str) and error else "unknown"
            raise BridgeError(f"{method}: {detail}")
        if response_ok is not True:
            raise BridgeError(f"{method}: malformed bridge response status")
        data = resp.get("data")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise BridgeError(f"{method}: malformed bridge response data")
        return data

    async def call(
        self,
        method: str,
        params: Optional[dict] = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        """Chờ JSON-RPC trong worker thread để không chặn event loop."""
        return await asyncio.to_thread(self.call_blocking, method, params, timeout)

    def _validate_contract(self, *, health_probe: bool = False) -> dict[str, Any]:
        call = self._call_blocking_impl if health_probe else self.call_blocking
        timeout = self.HEALTH_RPC_TIMEOUT if health_probe else self.CONTRACT_TIMEOUT
        hello = call("hello", None, timeout)
        protocol_version = hello.get("protocolVersion")
        if (
            type(protocol_version) is not int
            or protocol_version != _BRIDGE_PROTOCOL_VERSION
        ):
            raise BridgeError("bridge protocol version is incompatible")
        expected_version = BRIDGE_RELEASE_VERSION or _expected_package_version()
        bridge_version = hello.get("bridgeVersion")
        if not isinstance(bridge_version, str) or bridge_version != expected_version:
            raise BridgeError("bridge binary version does not match the Python package")
        raw_capabilities = hello.get("capabilities")
        if not isinstance(raw_capabilities, list) or not all(
            isinstance(item, str) for item in raw_capabilities
        ):
            raise BridgeError("bridge capabilities are invalid")
        missing = _BRIDGE_REQUIRED_CAPABILITIES.difference(raw_capabilities)
        if missing:
            raise BridgeError("bridge is missing required capabilities")
        if (
            self._reconnect_policy is not None
            and "structuredConnectionStatus" not in raw_capabilities
        ):
            raise BridgeError(
                "bridge capabilities do not include structuredConnectionStatus; "
                "build the bridge from the same source checkout"
            )
        return hello

    def _wait_for_connection(self, *, require_e2ee: bool, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        last_status: dict[str, Any] = {}
        while not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                required = "E2EE" if require_e2ee else "regular"
                raise BridgeError(f"{required} connection did not become ready")
            last_status = self.call_blocking(
                "isConnected",
                timeout=min(self.HEALTH_RPC_TIMEOUT, max(0.1, remaining)),
            )
            regular_ready = last_status.get("connected") is True
            e2ee_ready = last_status.get("e2eeConnected") is True
            failure = self._status_connection_error(last_status)
            if failure is not None:
                raise failure
            if regular_ready and (not require_e2ee or e2ee_ready):
                return
            self._stop_event.wait(min(self.CONNECTION_POLL_INTERVAL, remaining))
        raise BridgeError("bridge process is closing")

    @staticmethod
    def _status_connection_error(
        status: dict[str, Any],
    ) -> _BridgeConnectionError | None:
        raw_code = status.get("failureCode")
        failure_code = (
            raw_code
            if isinstance(raw_code, str) and raw_code in _SAFE_BRIDGE_FAILURE_CODES
            else ""
        )
        retryable_value = status.get("retryable")
        retryable = retryable_value if isinstance(retryable_value, bool) else None
        permanent = status.get("permanent") is True
        classification = _FAILURE_CLASS_BY_CODE.get(failure_code)
        if (
            classification in _TERMINAL_CONNECTION_ERRORS
            or permanent
            or retryable is False
        ):
            return _BridgeConnectionError(
                failure_code or "unknown",
                retryable=retryable,
                permanent=permanent,
            )
        return None

    def connect_client(
        self,
        connect_cfg: dict[str, Any],
        *,
        enable_e2ee: bool,
        reconnect_policy: ReconnectPolicy | None = None,
        on_retry: Callable[[str, int, float], None] | None = None,
    ) -> dict[str, Any]:
        """Validate contract and establish every requested transport."""
        if reconnect_policy is not None:
            # An explicit policy opts into the structured status contract.
            # Keep legacy direct ``_BridgeProcess`` callers compatible only
            # when they do not request the new reconnect behavior.
            self._reconnect_policy = reconnect_policy
        policy = reconnect_policy or self._reconnect_policy
        replacement_attempt = 0
        self._begin_recovery_transaction()
        try:
            while True:
                try:
                    return self._connect_client_generation(
                        connect_cfg,
                        enable_e2ee=enable_e2ee,
                        policy=policy,
                        on_retry=on_retry,
                    )
                except BridgeStartupError as exc:
                    if not self._generation_requires_replacement():
                        raise
                    if self._memory_only_e2ee and self._new_client_started:
                        loss = _BridgeConnectionError(
                            "device_state_lost", retryable=False, permanent=True
                        )
                        raise BridgeStartupError(exc.phase, loss) from loss
                    replacement_attempt += 1
                    if policy is None or not policy.allows(replacement_attempt):
                        raise
                    delay = policy.delay(replacement_attempt)
                    if on_retry is not None:
                        on_retry("network", replacement_attempt, delay)
                    if self._stop_event.wait(delay):
                        raise BridgeError("bridge process is closing") from exc
                    failed_proc: subprocess.Popen[bytes] | None
                    try:
                        failed_proc, _ = self._snapshot_process()
                    except BridgeError:
                        failed_proc = getattr(self, "_proc", None)
                    if failed_proc is not None:
                        self._terminate_process(failed_proc)
                    self._spawn()
                    self._client_initialized = False
                    self._new_client_started = False
        finally:
            self._end_recovery_transaction()

    def _connect_client_generation(
        self,
        connect_cfg: dict[str, Any],
        *,
        enable_e2ee: bool,
        policy: ReconnectPolicy | None,
        on_retry: Callable[[str, int, float], None] | None,
    ) -> dict[str, Any]:
        contract = self._run_startup_phase_with_retry(
            "contract", self._validate_contract, policy=policy, on_retry=on_retry
        )
        if connect_cfg.get("proxy") and "accountProxy" not in contract["capabilities"]:
            raise BridgeError("Bridge chưa hỗ trợ proxy theo tài khoản.")
        self._memory_only_e2ee = bool(
            enable_e2ee and connect_cfg.get("e2eeMemoryOnly") is True
        )
        self._new_client_started = True
        self._run_startup_phase(
            "new client",
            lambda: self.call_blocking(
                "newClient", connect_cfg, timeout=self.NEW_CLIENT_TIMEOUT
            ),
        )
        self._client_initialized = True
        info = self._run_startup_phase_with_retry(
            "regular connect",
            lambda: self.call_blocking("connect", timeout=self.REGULAR_CONNECT_TIMEOUT),
            policy=policy,
            on_retry=on_retry,
        )
        self._run_startup_phase_with_retry(
            "regular ready",
            lambda: self._wait_for_connection(
                require_e2ee=False,
                timeout=self.REGULAR_READY_TIMEOUT,
            ),
            policy=policy,
            on_retry=on_retry,
        )
        if enable_e2ee:
            self._run_startup_phase_with_retry(
                "E2EE connect",
                lambda: self.call_blocking(
                    "connectE2EE", timeout=self.E2EE_CONNECT_TIMEOUT
                ),
                policy=policy,
                on_retry=on_retry,
            )
            self._run_startup_phase_with_retry(
                "E2EE ready",
                lambda: self._wait_for_connection(
                    require_e2ee=True,
                    timeout=self.E2EE_READY_TIMEOUT,
                ),
                policy=policy,
                on_retry=on_retry,
            )
        return info

    def _generation_requires_replacement(self) -> bool:
        with self._state_lock:
            proc = self._proc
            generation = self._generation
            if proc.poll() is not None:
                return True
        with self._rpc_condition:
            return self._timed_out_generation == generation

    @classmethod
    def startup_timeout(cls, *, enable_e2ee: bool) -> float:
        """Hard ceiling above the sum of bounded startup phases."""
        timeout = (
            cls.CONTRACT_TIMEOUT
            + cls.NEW_CLIENT_TIMEOUT
            + cls.REGULAR_CONNECT_TIMEOUT
            + cls.REGULAR_READY_TIMEOUT
            + cls.STARTUP_TIMEOUT_MARGIN
        )
        if enable_e2ee:
            timeout += cls.E2EE_CONNECT_TIMEOUT + cls.E2EE_READY_TIMEOUT
        return timeout

    @staticmethod
    def _run_startup_phase(phase: str, action: Callable[[], _T]) -> _T:
        try:
            return action()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            raise BridgeStartupError(phase, exc) from exc

    def _run_startup_phase_with_retry(
        self,
        phase: str,
        action: Callable[[], _T],
        *,
        policy: ReconnectPolicy | None,
        on_retry: Callable[[str, int, float], None] | None,
    ) -> _T:
        attempt = 0
        while True:
            try:
                return self._run_startup_phase(phase, action)
            except BridgeStartupError as exc:
                reason = _classify_bridge_connection_error(exc)
                if self._generation_requires_replacement():
                    raise
                attempt += 1
                if reason != "network" or policy is None or not policy.allows(attempt):
                    raise
                delay = policy.delay(attempt)
                if on_retry is not None:
                    on_retry(reason, attempt, delay)
                if self._stop_event.wait(delay):
                    raise BridgeError("bridge process is closing") from exc

    def _probe_health(self) -> _BridgeHealth | None:
        _, generation = self._snapshot_process()
        with self._rpc_condition:
            if self._timed_out_generation == generation:
                raise BridgeError("a bridge RPC timed out")
            if self._active_rpc_calls > 0 or self._recovery_owner is not None:
                return None
            self._health_probe_active = True
        try:
            self._validate_contract(health_probe=True)
            if not self._connect_cfg:
                return _BridgeHealth(healthy=True)
            status = self._call_blocking_impl(
                "isConnected",
                None,
                self.HEALTH_RPC_TIMEOUT,
            )
            healthy = status.get("connected") is True and (
                not self._enable_e2ee or status.get("e2eeConnected") is True
            )
            raw_failure_code = status.get("failureCode")
            if self._account_transport is not None and raw_failure_code in (
                "auth_failed",
                "checkpoint_required",
            ):
                self._account_transport._require_auth()
            failure_code = (
                raw_failure_code
                if isinstance(raw_failure_code, str)
                and raw_failure_code in _SAFE_BRIDGE_FAILURE_CODES
                else ""
            )
            retryable_value = status.get("retryable")
            return _BridgeHealth(
                healthy=healthy,
                connected=status.get("connected") is True,
                e2ee_connected=status.get("e2eeConnected") is True,
                native_reconnecting=status.get("nativeReconnecting") is True,
                failure_code=failure_code,
                retryable=(
                    retryable_value if isinstance(retryable_value, bool) else None
                ),
                permanent=status.get("permanent") is True,
            )
        finally:
            with self._rpc_condition:
                self._health_probe_active = False
                self._rpc_condition.notify_all()

    # ------------------------------------------------------------------
    # Watchdog — auto-respawn
    # ------------------------------------------------------------------
    def start_watchdog(
        self, connect_cfg: dict[str, Any] | None = None, enable_e2ee: bool = True
    ) -> threading.Thread:
        """Khởi động watchdog thread giám sát subprocess.

        Khi bridge crash, treo RPC hoặc mất kết nối quá lâu, watchdog sẽ:
        1. Dừng generation lỗi và đợi theo reconnect policy.
        2. Respawn subprocess rồi xác thực protocol/version.
        3. Replay `newClient` + `connect` + `connectE2EE` theo cấu hình.
        4. Chỉ reset retry sau khi generation mới chạy ổn định.
        5. Emit `bridge_fatal` khi policy dừng retry hoặc gặp lỗi permanent.

        Direct `_BridgeProcess` callers không truyền policy vẫn dùng giới hạn
        legacy `MAX_RETRIES`; public listener luôn truyền `ReconnectPolicy`.
        """
        with self._state_lock:
            self._connect_cfg = dict(connect_cfg or {})
            if isinstance(self._connect_cfg.get("cookies"), dict):
                self._connect_cfg["cookies"] = dict(self._connect_cfg["cookies"])
            self._enable_e2ee = enable_e2ee
            if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
                return self._watchdog_thread
            if self._closed or self._stop_event.is_set():
                raise BridgeError("cannot start watchdog after bridge close")
            self._watchdog_thread = threading.Thread(
                target=self._watchdog_loop,
                daemon=True,
                name="bridge-watchdog",
            )
            self._watchdog_thread.start()
            return self._watchdog_thread

    def _watchdog_loop(self) -> None:
        failures = 0
        healthy_since = time.monotonic()
        unhealthy_checks = 0
        native_reconnecting = False
        native_retry_deadline = 0.0
        while not self._stop_event.is_set():
            if self._stop_event.wait(self.HEALTH_INTERVAL):
                return
            try:
                proc, _ = self._snapshot_process()
                if proc.poll() is not None:
                    raise BridgeError("bridge process exited")
                health = self._probe_health()
                if health is None:
                    continue
                reason = _FAILURE_CLASS_BY_CODE.get(health.failure_code, "unknown")
                if (
                    health.retryable is False
                    and reason not in _TERMINAL_CONNECTION_ERRORS
                ):
                    reason = "unknown"
                if (
                    health.permanent
                    or health.retryable is False
                    or reason in _TERMINAL_CONNECTION_ERRORS
                ):
                    self._enqueue_event(
                        {
                            "type": _BRIDGE_STATE_EVENT,
                            "data": {
                                "connected": False,
                                "e2eeConnected": False,
                                "reason": reason,
                            },
                        }
                    )
                    self._emit_bridge_fatal(reason=reason, retries=failures)
                    return
                if health.healthy:
                    unhealthy_checks = 0
                    if native_reconnecting:
                        self._enqueue_event(
                            {
                                "type": _BRIDGE_STATE_EVENT,
                                "data": {
                                    "connected": health.connected,
                                    "e2eeConnected": health.e2ee_connected,
                                },
                            }
                        )
                        native_reconnecting = False
                        native_retry_deadline = 0.0
                        healthy_since = time.monotonic()
                    stable_reset_after = (
                        self._reconnect_policy.stable_reset_after
                        if self._reconnect_policy is not None
                        else self.STABLE_UPTIME
                    )
                    if time.monotonic() - healthy_since >= stable_reset_after:
                        failures = 0
                    continue
                if health.native_reconnecting:
                    unhealthy_checks = 0
                    now = time.monotonic()
                    if not native_reconnecting or now >= native_retry_deadline:
                        attempt = failures + 1
                        if not self._recovery_retry_allowed(attempt):
                            reason = (
                                "retry_disabled"
                                if self._reconnect_policy is not None
                                and not self._reconnect_policy.enabled
                                else "retry_exhausted"
                            )
                            self._emit_bridge_fatal(reason=reason, retries=failures)
                            return
                        failures = attempt
                        delay = self._recovery_retry_delay(attempt)
                        native_retry_deadline = now + delay
                        self._enqueue_event(
                            {
                                "type": _BRIDGE_STATE_EVENT,
                                "data": {
                                    "connected": health.connected,
                                    "e2eeConnected": health.e2ee_connected,
                                    "reason": "network",
                                    "nativeReconnecting": True,
                                    "attempt": attempt,
                                    "nextRetryIn": delay,
                                },
                            }
                        )
                    native_reconnecting = True
                    continue
                native_reconnecting = False
                native_retry_deadline = 0.0
                unhealthy_checks += 1
                if unhealthy_checks < self.UNHEALTHY_CHECK_LIMIT:
                    continue
                raise BridgeError("bridge connection remained unhealthy")
            except BridgeError as exc:
                unhealthy_checks = 0
                reason = _classify_bridge_connection_error(exc)
                if reason in _TERMINAL_CONNECTION_ERRORS:
                    self._emit_bridge_fatal(reason=reason, retries=failures)
                    return

            recovered, failures = self._recover_process(failures)
            if not recovered:
                return
            healthy_since = time.monotonic()

    def _emit_bridge_fatal(self, *, reason: str, retries: int) -> None:
        safe_reason = (
            reason
            if reason
            in {
                "auth_required",
                "configuration",
                "protocol",
                "retry_exhausted",
                "retry_disabled",
                "device_state_lost",
                "unknown",
            }
            else "unknown"
        )
        self._enqueue_event(
            {
                "type": "bridge_fatal",
                "error": safe_reason,
                "reason": safe_reason,
                "retries": retries,
            }
        )

    def _recovery_retry_allowed(self, attempt: int) -> bool:
        if self._reconnect_policy is not None:
            return self._reconnect_policy.allows(attempt)
        return attempt <= self.MAX_RETRIES

    def _recovery_retry_delay(self, attempt: int) -> float:
        if self._reconnect_policy is not None:
            return self._reconnect_policy.delay(attempt)
        return self.BASE_BACKOFF * (2 ** (attempt - 1))

    def _enqueue_recovery_retry(self, reason: str, attempt: int, delay: float) -> None:
        self._enqueue_event(
            {
                "type": _BRIDGE_STATE_EVENT,
                "data": {
                    "connected": False,
                    "e2eeConnected": False,
                    "generationRecovering": True,
                    "reason": reason,
                    "attempt": attempt,
                    "nextRetryIn": delay,
                },
            }
        )

    def _recover_process(self, failures: int) -> tuple[bool, int]:
        """Replace and replay a generation while external RPC calls are gated."""
        try:
            self._begin_recovery_transaction()
        except BridgeError:
            return False, failures
        try:
            try:
                failed_proc, _ = self._snapshot_process()
            except BridgeError:
                failed_proc = None
            if failed_proc is not None:
                self._terminate_process(failed_proc)
            self._enqueue_event(
                {
                    "type": _BRIDGE_STATE_EVENT,
                    "data": {
                        "connected": False,
                        "e2eeConnected": False,
                        "generationRecovering": True,
                    },
                }
            )

            if self._memory_only_e2ee and self._client_initialized:
                self._emit_bridge_fatal(reason="device_state_lost", retries=failures)
                return False, failures

            while not self._stop_event.is_set():
                failures += 1
                if not self._recovery_retry_allowed(failures):
                    reason = (
                        "retry_disabled"
                        if self._reconnect_policy is not None
                        and not self._reconnect_policy.enabled
                        else "retry_exhausted"
                    )
                    _safe_print(
                        f"[{datetime.datetime.now()}] Bridge reconnect stopped "
                        f"({reason})."
                    )
                    self._emit_bridge_fatal(reason=reason, retries=failures - 1)
                    return False, failures

                backoff = self._recovery_retry_delay(failures)
                self._enqueue_recovery_retry("network", failures, backoff)
                _safe_print(
                    f"[{datetime.datetime.now()}] Bridge unavailable. "
                    f"Respawning in {backoff:.1f}s (attempt {failures})"
                )
                if self._stop_event.wait(backoff):
                    return False, failures

                spawned_proc: subprocess.Popen[bytes] | None = None
                try:
                    generation = self._spawn()
                    spawned_proc, _ = self._snapshot_process()
                    if self._connect_cfg:
                        self.connect_client(
                            self._connect_cfg,
                            enable_e2ee=self._enable_e2ee,
                            on_retry=self._enqueue_recovery_retry,
                        )
                    else:
                        self._validate_contract()
                    self._enqueue_event(
                        {
                            "type": _BRIDGE_STATE_EVENT,
                            "data": {
                                "connected": bool(self._connect_cfg),
                                "e2eeConnected": bool(
                                    self._connect_cfg and self._enable_e2ee
                                ),
                                "generationRecovering": False,
                                "generation": generation,
                            },
                        }
                    )
                    self._enqueue_event(
                        {
                            "type": "potential_message_gap",
                            "data": {
                                "reason": "bridge_respawn",
                                "generation": generation,
                            },
                        }
                    )
                    _safe_print(
                        f"[{datetime.datetime.now()}] Respawn successful "
                        f"(attempt {failures})"
                    )
                    return True, failures
                except Exception as exc:  # noqa: BLE001
                    if spawned_proc is not None:
                        self._terminate_process(spawned_proc)
                    detail = (
                        _format_exception_chain(exc)
                        if self._log_stderr
                        else type(exc).__name__
                    )
                    _safe_print(f"[{datetime.datetime.now()}] Respawn failed: {detail}")
                    reason = _classify_bridge_connection_error(exc)
                    if reason in _TERMINAL_CONNECTION_ERRORS:
                        self._emit_bridge_fatal(reason=reason, retries=failures)
                        return False, failures
            return False, failures
        finally:
            self._end_recovery_transaction()

    def _terminate_process(
        self, proc: subprocess.Popen[bytes], *, graceful_timeout: float = 1.0
    ) -> None:
        with self._state_lock:
            current_proc = getattr(self, "_proc", None)
            generation = self._generation if current_proc is proc else None
            writer_queue = self._writer_queue if current_proc is proc else None
        if writer_queue is not None:
            writer_queue.put(None)
        if proc.poll() is not None:
            if generation is not None:
                self._fail_pending_generation(generation, "bridge terminated")
            return
        try:
            proc.terminate()
            proc.wait(timeout=graceful_timeout)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                return
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            if generation is not None:
                self._fail_pending_generation(generation, "bridge terminated")

    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            proc = self._proc
            watchdog = self._watchdog_thread
        with self._rpc_condition:
            self._rpc_condition.notify_all()

        with self._state_lock:
            writer_queue = self._writer_queue
            write_lock = self._write_lock
        writer_queue.put(None)

        if proc.poll() is None:
            acquired_write_lock = write_lock.acquire(
                timeout=self.CLOSE_WRITE_LOCK_TIMEOUT
            )
            if acquired_write_lock:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    write_lock.release()
            else:
                self._terminate_process(proc, graceful_timeout=0.0)
            if proc.poll() is None:
                try:
                    proc.wait(timeout=self.CLOSE_GRACEFUL_TIMEOUT)
                except subprocess.TimeoutExpired:
                    self._terminate_process(proc, graceful_timeout=0.0)

        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=(2 * self.HEALTH_RPC_TIMEOUT) + 1.0)
        with self._state_lock:
            self._connect_cfg = {}

        failed: list[Queue[dict[str, Any]]] = []
        with self._pending_lock:
            for _, queue in self._pending.values():
                failed.append(queue)
            self._pending.clear()
        for queue in failed:
            queue.put({"ok": False, "error": "bridge closed"})


# ---------------------------------------------------------------------------
# Cookie helper
# ---------------------------------------------------------------------------

_REQUIRED_COOKIES = ("c_user", "xs", "datr", "fr")

# ---------------------------------------------------------------------------
# Public listener — API tương thích với _listening.py
# ---------------------------------------------------------------------------


class listeningE2EEEvent:
    """Lắng nghe tin nhắn (regular + E2EE).

    Tương thích với `listeningEvent` của _listening.py:
        l = listeningE2EEEvent(dataFB)
        await l.connect_mqtt()        # async; cleanup đầy đủ khi task bị hủy
        # hoặc l.connect_mqtt_blocking() trong worker thread riêng

    Bổ sung:
        @l.on_message
        def handler(evt: dict): ...

        l.send_e2ee_message(chat_jid, "pong",
                            reply_to_id=..., reply_to_sender_jid=...)
    """

    _RECENT_MESSAGE_TTL = 10 * 60.0
    _MAX_RECENT_MESSAGE_KEYS = 2048
    _proxy: str | None = None
    _metrics: BotMetrics | None = None
    _send_permitted: Callable[[], bool] | None = None

    def __init__(
        self,
        dataFB: dict,
        *,
        log_level: str = "none",
        device_path: Optional[str] = None,
        e2ee_memory_only: bool = True,
        enable_e2ee: bool = True,
        binary_path: Optional[str] = None,
        debug_errors: bool = False,
        reconnect_policy: ReconnectPolicy | None = None,
        on_connection_state: Callable[[dict[str, Any]], None] | None = None,
        proxy: str | None = None,
        metrics: BotMetrics | None = None,
    ) -> None:
        self.dataFB = dataFB
        self.log_level = log_level
        self.device_path = device_path
        self.e2ee_memory_only = e2ee_memory_only
        self.enable_e2ee = enable_e2ee
        self.debug_errors = debug_errors
        self._binary_path_override = binary_path
        self._proxy = normalize_proxy(proxy)
        self._metrics = metrics
        if reconnect_policy is not None and not isinstance(
            reconnect_policy, ReconnectPolicy
        ):
            raise TypeError("reconnect_policy must be ReconnectPolicy or None")
        self.reconnect_policy = reconnect_policy or ReconnectPolicy()

        self._on_message: Callable[[dict[str, Any]], None] | None = None
        self._bridge: Optional[_BridgeProcess] = None
        self._lifecycle_lock = threading.Lock()
        self._run_started = False
        self._stop = threading.Event()
        self._startup_done = threading.Event()
        self._connected = threading.Event()
        self._e2ee_connected = threading.Event()
        self._startup_error: BaseException | None = None
        self._connection_tracker = ConnectionStateTracker(on_connection_state)
        self._recent_message_keys: OrderedDict[str, float] = OrderedDict()

        self.bodyResults = self._fresh_body()
        self.e2eeBodyResults: dict[str, Any] = {"chatJid": None, "senderJid": None}

        # Compat fields. Do not fetch the full inbox/thread list here: it can
        # block bridge startup for a long time and is not needed by the E2EE RPC listener.
        self.fbt: dict[str, Any] = {}
        self.lastSeqID = None
        self.syncToken = None

    # ------------------------------------------------------------------
    @staticmethod
    def _fresh_body() -> dict[str, Any]:
        return {
            "body": None,
            "timestamp": 0,
            "userID": 0,
            "messageID": None,
            "replyToID": 0,
            "type": None,
            "attachments": {"id": 0, "url": None},
            "mentions": [],
        }

    def on_message(
        self, fn: Callable[[dict[str, Any]], None]
    ) -> Callable[[dict[str, Any]], None]:
        self._on_message = fn
        return fn

    @property
    def connection_state(self) -> str:
        return str(self._connection_tracker.snapshot()["state"])

    @property
    def connection_status(self) -> dict[str, Any]:
        return self._connection_tracker.snapshot()

    def set_connection_state_callback(
        self, callback: Callable[[dict[str, Any]], None] | None
    ) -> None:
        self._connection_tracker.set_callback(callback)

    def _update_connection_state(
        self,
        state: str,
        reason: str = "",
        attempt: int = 0,
        next_retry_in: float = 0.0,
    ) -> None:
        self._connection_tracker.update(
            state,
            reason=reason,
            attempt=attempt,
            next_retry_in=next_retry_in,
        )
        if self._metrics is not None:
            status = self._connection_tracker.snapshot()
            self._metrics._connection_changed(status["state"], status["attempt"])

    def get_last_seq_id(self):
        self.lastSeqID = self.fbt.get("last_seq_id")
        _safe_print(f"[{datetime.datetime.now()}] last_seq_id đã được cập nhật")
        return self.lastSeqID

    @property
    def startup_timeout(self) -> float:
        """Safety ceiling for callers; each bridge phase still owns its timeout."""
        return _BridgeProcess.startup_timeout(enable_e2ee=self.enable_e2ee)

    def wait_until_connected(
        self, timeout: float = 60.0, *, require_e2ee: bool = False
    ) -> bool:
        """Đợi listener handshake xong trước khi gửi/đọc event.

        `connect_mqtt_blocking()` thường chạy trong daemon thread. Nếu caller
        gửi message ngay sau `Thread.start()` thì rất dễ đụng race: bridge mới
        spawn nhưng chưa `connect`/`connectE2EE`, poll loop cũng chưa chạy.
        """
        if timeout < 0:
            raise ValueError("timeout must not be negative")
        deadline = time.monotonic() + timeout
        if not self._startup_done.wait(timeout):
            return False
        if self._startup_error is not None:
            raise self._startup_error
        remaining = max(0.0, deadline - time.monotonic())
        if not self._connected.wait(remaining):
            return False
        if not require_e2ee or not self.enable_e2ee:
            return True
        remaining = max(0.0, deadline - time.monotonic())
        if not self._e2ee_connected.wait(remaining):
            if self._startup_error is not None:
                raise self._startup_error
            return False
        return True

    # ------------------------------------------------------------------
    def _build_cookie_dict(self) -> dict[str, str]:
        cks = parse_cookie_string(self.dataFB["cookieFacebook"])
        missing = [c for c in _REQUIRED_COOKIES if c not in cks]
        if missing:
            raise ValueError(
                f"Thiếu cookie bắt buộc cho E2EE bridge: {missing}. "
                f"Cookie hiện có: {list(cks)}"
            )
        keep = {"c_user", "xs", "datr", "fr", "sb", "wd", "presence"}
        return {k: v for k, v in cks.items() if k in keep}

    # ------------------------------------------------------------------
    def _claim_run(
        self,
        *,
        cancelled: threading.Event | None = None,
        claimed: threading.Event | None = None,
    ) -> None:
        """Claim this single-use listener before mutating lifecycle state."""
        with self._lifecycle_lock:
            if cancelled is not None and cancelled.is_set():
                raise BridgeError("listener start was cancelled")
            if self._run_started or self._stop.is_set():
                raise RuntimeError(
                    "E2EE listener instances are single-use; create a new instance."
                )
            self._run_started = True
            self._startup_error = None
            self._startup_done.clear()
            self._connected.clear()
            self._e2ee_connected.clear()
        self._update_connection_state("starting")
        cancelled_during_claim = False
        with self._lifecycle_lock:
            if cancelled is not None and cancelled.is_set():
                self._stop.set()
                self._startup_done.set()
                cancelled_during_claim = True
            elif claimed is not None:
                claimed.set()
        if cancelled_during_claim:
            self._update_connection_state("stopped", reason="stopped")
            raise BridgeError("listener start was cancelled")

    def _on_startup_retry(self, reason: str, attempt: int, delay: float) -> None:
        self._connected.clear()
        self._e2ee_connected.clear()
        self._update_connection_state(
            "reconnecting",
            reason=reason,
            attempt=attempt,
            next_retry_in=delay,
        )

    def connect_mqtt_blocking(
        self,
        *,
        _cancelled: threading.Event | None = None,
        _claimed: threading.Event | None = None,
    ) -> None:
        """Khởi động bridge subprocess + connect Messenger (blocking poll loop).

        Startup fail closed nếu protocol/version hoặc transport E2EE không sẵn
        sàng. Sau đó watchdog tự động respawn khi subprocess crash/treo/mất kết
        nối theo reconnect policy; native socket reconnect tiếp tục chạy trong
        Go bridge mà không respawn process còn khỏe.
        """
        self._claim_run(cancelled=_cancelled, claimed=_claimed)
        bridge: _BridgeProcess | None = None
        try:
            binary = (
                Path(self._binary_path_override)
                if self._binary_path_override
                else _resolve_binary()
            )
            bridge = _BridgeProcess(
                binary,
                log_stderr=self.debug_errors,
                reconnect_policy=self.reconnect_policy,
            )
            bridge._metrics = self._metrics
            bridge._send_permitted = self._send_permitted
            with self._lifecycle_lock:
                if self._stop.is_set():
                    raise BridgeError("listener stopped during bridge startup")
                self._bridge = bridge

            cfg: dict[str, Any] = {
                "cookies": self._build_cookie_dict(),
                "platform": "facebook",
                "logLevel": self.log_level,
                "e2eeMemoryOnly": self.e2ee_memory_only,
            }
            if self.device_path:
                cfg["devicePath"] = self.device_path
            if self._proxy is not None:
                cfg["proxy"] = self._proxy

            bridge.connect_client(
                cfg,
                enable_e2ee=self.enable_e2ee,
                reconnect_policy=self.reconnect_policy,
                on_retry=self._on_startup_retry,
            )
            # Khởi động watchdog — auto-respawn khi bridge crash
            bridge.start_watchdog(connect_cfg=cfg, enable_e2ee=self.enable_e2ee)
            with self._lifecycle_lock:
                if self._bridge is not bridge or self._stop.is_set():
                    raise BridgeError("listener stopped during bridge startup")
                self._connected.set()
                if self.enable_e2ee:
                    self._e2ee_connected.set()
                self._startup_done.set()
            self._update_connection_state("connected")

            _safe_print(f"[{datetime.datetime.now()}] Bridge login succeeded")
            if self.enable_e2ee:
                _safe_print(f"[{datetime.datetime.now()}] E2EE connected")

            self._poll_loop(bridge)
        except BaseException as exc:
            self._startup_error = exc
            self._connected.clear()
            self._e2ee_connected.clear()
            self._startup_done.set()
            if not self._stop.is_set():
                reason = _classify_bridge_connection_error(exc)
                self._update_connection_state(
                    "auth_required" if reason == "auth_required" else "fatal",
                    reason=reason,
                )
            self._stop_listener(preserve_state=True)
            if bridge is not None:
                bridge.close()
            raise

    async def connect_mqtt(self) -> None:
        """Chạy poll loop ngoài event loop và join worker khi bị hủy.

        Bridge/RPC I/O có timeout riêng; cancellation đợi worker thoát thay vì
        trả về sớm rồi để một listener mồ côi tiếp tục chạy nền.
        """
        cancelled = threading.Event()
        claimed = threading.Event()
        worker = asyncio.create_task(
            asyncio.to_thread(
                self.connect_mqtt_blocking,
                _cancelled=cancelled,
                _claimed=claimed,
            )
        )
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled.set()
            with self._lifecycle_lock:
                owns_listener = claimed.is_set()
            await finish_listener_worker(worker, self.stop if owns_listener else None)
            raise

    def stop(self) -> None:
        self._stop_listener(preserve_state=False)

    def _stop_listener(self, *, preserve_state: bool) -> None:
        self._stop.set()
        self._startup_done.set()
        self._connected.clear()
        self._e2ee_connected.clear()
        if not preserve_state:
            self._update_connection_state("stopped", reason="stopped")
        with self._lifecycle_lock:
            bridge = self._bridge
            self._bridge = None
        if bridge is not None:
            bridge.close()

    # ------------------------------------------------------------------
    def _poll_loop(self, bridge: _BridgeProcess | None = None) -> None:
        """Event dispatch loop — chỉ lắng nghe và dispatch events.

        Watchdog thread xử lý respawn độc lập, poll loop không cần
        quan tâm đến reconnect logic nữa.
        """
        if bridge is None:
            with self._lifecycle_lock:
                bridge = self._bridge
        if bridge is None:
            raise BridgeError("bridge process is not available")

        generation_recovering = False
        try:
            while not self._stop.is_set():
                try:
                    evt = bridge.events.get(timeout=1.0)
                except Empty:
                    continue

                event_type = evt.get("type")
                if event_type == _BRIDGE_STATE_EVENT:
                    state = evt.get("data") or {}
                    if state.get("generationRecovering") is True:
                        generation_recovering = True
                    elif state.get("generationRecovering") is False:
                        generation_recovering = False
                    if state.get("connected") is True:
                        self._connected.set()
                    else:
                        self._connected.clear()
                    if state.get("e2eeConnected") is True:
                        self._e2ee_connected.set()
                    else:
                        self._e2ee_connected.clear()
                    all_ready = self._connected.is_set() and (
                        not self.enable_e2ee or self._e2ee_connected.is_set()
                    )
                    if all_ready:
                        generation_recovering = False
                        self._update_connection_state("connected")
                    else:
                        reason = state.get("reason")
                        safe_reason = (
                            reason
                            if reason
                            in {
                                "network",
                                "auth_required",
                                "configuration",
                                "protocol",
                                "unknown",
                            }
                            else "network"
                        )
                        attempt = state.get("attempt")
                        next_retry = state.get("nextRetryIn")
                        self._update_connection_state(
                            (
                                "auth_required"
                                if safe_reason == "auth_required"
                                else (
                                    "fatal"
                                    if safe_reason in {"configuration", "protocol"}
                                    else "reconnecting"
                                )
                            ),
                            reason=safe_reason,
                            attempt=(
                                attempt if type(attempt) is int and attempt >= 0 else 0
                            ),
                            next_retry_in=(
                                float(next_retry)
                                if isinstance(next_retry, (int, float))
                                and not isinstance(next_retry, bool)
                                and next_retry >= 0
                                else 0.0
                            ),
                        )
                    continue

                if event_type == "bridge_fatal":
                    self._connected.clear()
                    self._e2ee_connected.clear()
                    raw_reason = evt.get("reason")
                    reason = (
                        raw_reason
                        if raw_reason
                        in {
                            "auth_required",
                            "configuration",
                            "protocol",
                            "retry_exhausted",
                            "retry_disabled",
                            "device_state_lost",
                            "unknown",
                        }
                        else "unknown"
                    )
                    self._update_connection_state(
                        "auth_required" if reason == "auth_required" else "fatal",
                        reason=reason,
                    )
                    detail = (
                        _redact_bridge_text(evt.get("error"))
                        if self.debug_errors
                        else "details hidden"
                    )
                    _safe_print(f"[{datetime.datetime.now()}] bridge_fatal: {detail}")
                    if reason == "auth_required":
                        raise BridgeError("bridge authentication is required")
                    if reason == "device_state_lost":
                        raise BridgeError("bridge memory-only device state was lost")
                    raise BridgeError("bridge watchdog exhausted its retry budget")

                terminal_error: BridgeError | None = None
                if event_type == "closed":
                    self._connected.clear()
                    self._e2ee_connected.clear()
                    generation_recovering = True
                    self._update_connection_state("reconnecting", reason="network")
                elif event_type in {"ready", "reconnected"}:
                    if not generation_recovering:
                        self._connected.set()
                        if not self.enable_e2ee or self._e2ee_connected.is_set():
                            self._update_connection_state("connected")
                elif event_type == "e2eeConnected":
                    if not generation_recovering:
                        self._e2ee_connected.set()
                        if self._connected.is_set():
                            self._update_connection_state("connected")
                elif event_type == "disconnected":
                    data = evt.get("data") or {}
                    if data.get("isE2EE") is True:
                        self._e2ee_connected.clear()
                    else:
                        self._connected.clear()
                        self._e2ee_connected.clear()
                    failure_code = data.get("failureCode")
                    reason = (
                        _FAILURE_CLASS_BY_CODE.get(failure_code, "unknown")
                        if isinstance(failure_code, str)
                        else "unknown"
                    )
                    if reason == "unknown" and data.get("retryable") is True:
                        reason = "network"
                    if (
                        data.get("permanent") is True
                        or reason in _TERMINAL_CONNECTION_ERRORS
                    ):
                        self._update_connection_state(
                            "auth_required" if reason == "auth_required" else "fatal",
                            reason=reason,
                        )
                        terminal_error = BridgeError(
                            "bridge authentication is required"
                            if reason == "auth_required"
                            else f"bridge connection failed ({reason})"
                        )
                    else:
                        if not self.reconnect_policy.allows(1):
                            terminal_reason = (
                                "retry_disabled"
                                if not self.reconnect_policy.enabled
                                else "retry_exhausted"
                            )
                            self._update_connection_state(
                                "fatal", reason=terminal_reason
                            )
                            terminal_error = BridgeError(
                                "bridge reconnect policy does not allow a retry"
                            )
                        else:
                            self._update_connection_state(
                                "reconnecting",
                                reason="network" if reason == "unknown" else reason,
                                attempt=1,
                                next_retry_in=self.reconnect_policy.delay(1),
                            )
                elif event_type == "potential_message_gap":
                    self._update_connection_state(
                        self.connection_state,
                        reason="message_gap_possible",
                    )

                self._dispatch(evt)
                if terminal_error is not None:
                    raise terminal_error

        finally:
            self._stop_listener(
                preserve_state=self.connection_state in {"auth_required", "fatal"}
            )

    # ------------------------------------------------------------------
    def _dispatch(self, evt: dict[str, Any]) -> None:
        etype = evt.get("type")
        data = evt.get("data") or {}

        if etype in {"message", "e2eeMessage"} and self._is_duplicate_message(data):
            return
        if etype in {"message", "e2eeMessage"} and self._metrics is not None:
            self._metrics._received_message()

        if etype == "message":
            self._populate_regular(data)
        elif etype == "e2eeMessage":
            self._populate_e2ee(data)
        elif etype == "ready":
            _safe_print(
                f"[{datetime.datetime.now()}] ready: "
                f"isNewSession={data.get('isNewSession')}"
            )
        elif etype == "e2eeConnected":
            _safe_print(f"[{datetime.datetime.now()}] e2eeConnected")
        elif etype == "disconnected":
            detail = f": {_redact_bridge_text(data)}" if self.debug_errors else ""
            _safe_print(f"[{datetime.datetime.now()}] disconnected{detail}")
        elif etype == "error":
            detail = (
                _redact_bridge_text(data) if self.debug_errors else "payload hidden"
            )
            _safe_print(f"[{datetime.datetime.now()}] bridge error ({detail})")

        if self._on_message:
            try:
                self._on_message(evt)
            except Exception as exc:  # noqa: BLE001
                detail = (
                    _redact_bridge_text(str(exc))
                    if self.debug_errors
                    else "details hidden"
                )
                _safe_print(
                    f"[{datetime.datetime.now()}] handler raised: "
                    f"{type(exc).__name__} ({detail})"
                )

    def _is_duplicate_message(self, data: dict[str, Any]) -> bool:
        message_id = data.get("id")
        if not isinstance(message_id, (str, int)) or isinstance(message_id, bool):
            return False
        if isinstance(message_id, str) and not message_id:
            return False
        encoded = str(message_id).encode("utf-8", errors="strict")
        key = hashlib.sha256(encoded).hexdigest()
        now = time.monotonic()
        cutoff = now - self._RECENT_MESSAGE_TTL
        while self._recent_message_keys:
            _, seen_at = next(iter(self._recent_message_keys.items()))
            if seen_at >= cutoff:
                break
            self._recent_message_keys.popitem(last=False)
        if key in self._recent_message_keys:
            return True
        self._recent_message_keys[key] = now
        while len(self._recent_message_keys) > self._MAX_RECENT_MESSAGE_KEYS:
            self._recent_message_keys.popitem(last=False)
        return False

    def _populate_regular(self, msg: dict[str, Any]) -> None:
        body = self._fresh_body()
        body["body"] = msg.get("text")
        body["timestamp"] = msg.get("timestampMs", 0)
        body["userID"] = msg.get("senderId", 0)
        body["messageID"] = msg.get("id")
        body["replyToID"] = msg.get("threadId", 0)
        body["type"] = "thread"
        body["mentions"] = msg.get("mentions", [])

        atts = msg.get("attachments") or []
        if atts:
            first = atts[0]
            body["attachments"]["id"] = (
                first.get("stickerId") or first.get("fileSize") or 0
            )
            body["attachments"]["url"] = first.get("url") or first.get("previewUrl")

        self.bodyResults = body
        self.e2eeBodyResults = {"chatJid": None, "senderJid": None}

    def _populate_e2ee(self, msg: dict[str, Any]) -> None:
        body = self._fresh_body()
        body["body"] = msg.get("text")
        body["timestamp"] = msg.get("timestampMs", 0)
        body["userID"] = msg.get("senderId", 0)
        body["messageID"] = msg.get("id")
        body["replyToID"] = msg.get("threadId", 0)
        body["type"] = "e2ee"
        body["mentions"] = msg.get("mentions", [])

        atts = msg.get("attachments") or []
        if atts:
            first = atts[0]
            body["attachments"]["id"] = first.get("stickerId") or 0
            body["attachments"]["url"] = first.get("url") or first.get("previewUrl")

        self.bodyResults = body
        self.e2eeBodyResults = {
            "chatJid": msg.get("chatJid"),
            "senderJid": msg.get("senderJid"),
        }

    # ------------------------------------------------------------------
    # Helper sender APIs
    def _require_bridge(self) -> _BridgeProcess:
        with self._lifecycle_lock:
            bridge = self._bridge
            stopped = self._stop.is_set()
        if bridge is None or stopped:
            raise RuntimeError("Chưa kết nối — gọi connect_mqtt() trước.")
        return bridge

    @property
    def actions(self) -> BridgeActions:
        """Trả về BridgeActions gắn với tiến trình bridge đang hoạt động."""
        from _messaging._bridge_actions import BridgeActions

        return BridgeActions(self._require_bridge())

    def send_message_blocking(
        self, thread_id: int, text: str, reply_to_id: str = ""
    ) -> dict[str, Any]:
        bridge = self._require_bridge()
        opts: dict[str, Any] = {"threadId": thread_id, "text": text}
        if reply_to_id:
            opts["replyToId"] = reply_to_id
        return bridge.call_blocking("sendMessage", opts)

    async def send_message(
        self, thread_id: int, text: str, reply_to_id: str = ""
    ) -> dict[str, Any]:
        bridge = self._require_bridge()
        opts: dict[str, Any] = {"threadId": thread_id, "text": text}
        if reply_to_id:
            opts["replyToId"] = reply_to_id
        return await bridge.call("sendMessage", opts)

    def send_e2ee_message_blocking(
        self,
        chat_jid: str,
        text: str,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        bridge = self._require_bridge()
        return bridge.call_blocking(
            "sendE2EEMessage",
            {
                "chatJid": chat_jid,
                "text": text,
                "replyToId": reply_to_id,
                "replyToSenderJid": reply_to_sender_jid,
            },
        )

    async def send_e2ee_message(
        self,
        chat_jid: str,
        text: str,
        reply_to_id: str = "",
        reply_to_sender_jid: str = "",
    ) -> dict[str, Any]:
        bridge = self._require_bridge()
        return await bridge.call(
            "sendE2EEMessage",
            {
                "chatJid": chat_jid,
                "text": text,
                "replyToId": reply_to_id,
                "replyToSenderJid": reply_to_sender_jid,
            },
        )
