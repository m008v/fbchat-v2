"""Tìm kiếm, kiểm tra toàn vẹn SHA-256 và tải binary Go bridge."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import platform
import re
import stat
import sys
import sysconfig
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx

from _core import __version__ as _PACKAGE_VERSION
from _messaging._bridge_checksums import BRIDGE_RELEASE_VERSION, BRIDGE_SHA256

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
_BRIDGE_RELEASE_REPOSITORY = "m008v/fbchat-v2"


class BridgeBinaryError(RuntimeError):
    """Lỗi cục bộ khi kiểm tra bridge, không thử lại như lỗi mạng."""

    failure_code = "config_invalid"


class BridgeChecksumMismatch(BridgeBinaryError):
    """Đã đọc được binary và SHA-256 tin cậy nhưng chúng không khớp."""


def _ns_or_self(_ns: Any) -> Any:  # Dùng module hiện tại nếu thiếu namespace.
    return _ns if _ns is not None else sys.modules[__name__]


def _checkout_root(module_file: str | Path | None = None) -> Path:  # Tìm gốc dự án.
    """Trả về thư mục gốc checkout tương ứng với vị trí package."""
    anchor = Path(module_file or __file__).resolve()
    return anchor.parents[2]


def _call_ns(
    ns: Any, override_name: str, fallback: Any, *args: Any, **kwargs: Any
) -> Any:  # Truyền namespace khi gọi hàm dự phòng.
    fn = getattr(ns, override_name, None)
    if fn is not None:
        return fn(*args, **kwargs)
    return fallback(*args, _ns=ns, **kwargs)


def _call_plain(
    ns: Any, override_name: str, fallback: Any, *args: Any, **kwargs: Any
) -> Any:  # Gọi hàm đã chọn mà không truyền namespace.
    fn = getattr(ns, override_name, None)
    if fn is not None:
        return fn(*args, **kwargs)
    return fallback(*args, **kwargs)


def binary_name() -> str:  # Chọn tên tệp bridge theo hệ điều hành.
    """Tên file thực thi của bridge trên nền tảng hiện tại."""
    return (
        "fbchat-bridge-e2ee.exe"
        if sys.platform.startswith("win")
        else "fbchat-bridge-e2ee"
    )


def is_source_checkout(*, _ns: Any = None) -> bool:  # Tìm pyproject.toml ở gốc dự án.
    """Kiểm tra module đang chạy từ source checkout có pyproject.toml hay không."""
    ns = _ns_or_self(_ns)
    return (_checkout_root(getattr(ns, "__file__", None)) / "pyproject.toml").is_file()


def expected_package_version(*, _ns: Any = None) -> str:  # Ưu tiên phiên bản từ dự án.
    """Resolve version from the checkout instead of stale installed metadata."""
    ns = _ns_or_self(_ns)
    if _call_ns(ns, "_is_source_checkout", is_source_checkout):
        pyproject = _checkout_root(getattr(ns, "__file__", None)) / "pyproject.toml"
        match = re.search(
            r'^version\s*=\s*"([0-9A-Za-z][0-9A-Za-z._+-]*)"\s*$',
            pyproject.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        if match is None:
            raise RuntimeError("Không đọc được phiên bản bridge từ pyproject.toml.")
        return match.group(1)
    return str(getattr(ns, "_PACKAGE_VERSION", _PACKAGE_VERSION))


def expected_bridge_version(*, _ns: Any = None) -> str:  # Ưu tiên bản bridge đã ghim.
    """Phiên bản bridge kỳ vọng theo metadata phát hành hoặc checkout."""
    ns = _ns_or_self(_ns)
    release_ver = getattr(ns, "BRIDGE_RELEASE_VERSION", BRIDGE_RELEASE_VERSION)
    if release_ver:
        return str(release_ver)
    return str(_call_ns(ns, "_expected_package_version", expected_package_version))


def bridge_cache_path(*, _ns: Any = None) -> Path:  # Tách cache theo phiên bản gói.
    """Đường dẫn cache người dùng cho binary bridge theo từng phiên bản."""
    ns = _ns_or_self(_ns)
    version = _call_ns(ns, "_expected_package_version", expected_package_version)
    if not _RELEASE_VERSION_PATTERN.fullmatch(version):
        raise RuntimeError("Phiên bản package không hợp lệ cho thư mục cache bridge.")
    if sys.platform.startswith("win"):
        cache_root = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    else:
        cache_root = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    bname = _call_plain(ns, "_binary_name", binary_name)
    return cache_root / "fbchat-v2" / "bridge" / f"v{version}" / bname


def default_binary_path(*, _ns: Any = None) -> Path:  # Chọn đường dẫn build hoặc cache.
    """Đường dẫn binary mặc định (build/ trong checkout hoặc thư mục cache)."""
    ns = _ns_or_self(_ns)
    if _call_ns(ns, "_is_source_checkout", is_source_checkout):
        bname = _call_plain(ns, "_binary_name", binary_name)
        return _checkout_root(getattr(ns, "__file__", None)) / "build" / bname
    return Path(_call_ns(ns, "_bridge_cache_path", bridge_cache_path))


def bridge_binary_for_use(
    *, _ns: Any = None
) -> tuple[Path, str]:  # Chọn tệp bridge và xác định nguồn.
    """Xác định ứng viên binary và nguồn ('override', 'source' hoặc 'cache')."""
    ns = _ns_or_self(_ns)
    override = os.environ.get("FBCHAT_E2EE_BIN")
    if override:
        return Path(override), "override"
    candidate = Path(_call_ns(ns, "_default_binary_path", default_binary_path))
    if _call_ns(ns, "_is_source_checkout", is_source_checkout):
        if candidate.exists():
            return candidate, "source"
        return Path(_call_ns(ns, "_bridge_cache_path", bridge_cache_path)), "cache"
    return candidate, "cache"


def source_bridge_inputs(*, _ns: Any = None) -> list[Path]:  # Liệt kê tệp để dựng Go.
    """Liệt kê source/asset có thể làm thay đổi bridge được build."""
    ns = _ns_or_self(_ns)
    bridge_root = _checkout_root(getattr(ns, "__file__", None)) / "bridge-e2ee"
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


def source_bridge_is_stale(
    binary: Path, *, _ns: Any = None
) -> bool:  # Phát hiện bridge cần dựng lại.
    """So mtime để chặn source checkout vô tình chạy build cũ."""
    ns = _ns_or_self(_ns)
    binary_mtime = binary.stat().st_mtime_ns
    source_inputs = _call_ns(ns, "_source_bridge_inputs", source_bridge_inputs)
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


def normalize_bridge_digest(value: str) -> str:  # Chuẩn hóa SHA-256 về hex chữ thường.
    """Chuẩn hóa chuỗi SHA-256 64 ký tự hex cho binary bridge."""
    expected_sha256 = value.strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise BridgeBinaryError(
            "Thiếu checksum SHA-256 tin cậy cho bridge. Hãy tự build, đặt "
            "FBCHAT_E2EE_BIN hoặc cung cấp FBCHAT_E2EE_SHA256 từ nguồn độc lập."
        )
    return expected_sha256


def release_version_and_digest(
    binary_name_val: str, *, _ns: Any = None
) -> tuple[str, str]:  # Lấy phiên bản và SHA-256 tin cậy của bridge.
    """Lấy phiên bản phát hành và SHA-256 tin cậy cho asset nền tảng."""
    ns = _ns_or_self(_ns)
    release_ver = getattr(ns, "BRIDGE_RELEASE_VERSION", BRIDGE_RELEASE_VERSION)
    pkg_ver = str(getattr(ns, "_PACKAGE_VERSION", _PACKAGE_VERSION))
    package_version = (
        pkg_ver
        if release_ver
        else _call_ns(ns, "_expected_package_version", expected_package_version)
    )
    release_version = str(release_ver or package_version)
    if not _RELEASE_VERSION_PATTERN.fullmatch(release_version):
        raise RuntimeError("Phiên bản package không hợp lệ để tải bridge an toàn.")
    if release_ver and release_ver != package_version:
        raise RuntimeError(
            "Bảng checksum bridge không khớp phiên bản package đang cài đặt."
        )

    sha_map = getattr(ns, "BRIDGE_SHA256", BRIDGE_SHA256)
    expected_sha256 = _call_plain(
        ns,
        "_normalize_bridge_digest",
        normalize_bridge_digest,
        os.environ.get("FBCHAT_E2EE_SHA256") or sha_map.get(binary_name_val) or "",
    )
    return release_version, expected_sha256


def validate_https_download_url(url: str) -> None:  # Chỉ nhận URL HTTPS GitHub tin cậy.
    """Chặn mọi URL tải xuống không dùng HTTPS hoặc nằm ngoài host GitHub tin cậy."""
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


def sha256_file(path: Path) -> str:  # Tính SHA-256 của tệp bridge tối đa 200 MiB.
    """Tính SHA-256 của file binary trong giới hạn kích thước cho phép."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(64 * 1024), b""):
            total += len(chunk)
            if total > _MAX_BRIDGE_SIZE:
                raise BridgeBinaryError("Bridge vượt quá giới hạn 200 MiB.")
            digest.update(chunk)
    if total == 0:
        raise BridgeBinaryError("Bridge rỗng.")
    return digest.hexdigest()


def platform_bridge_asset() -> tuple[str, str]:  # Chọn bridge theo hệ điều hành và CPU.
    """Suy ra tên asset release và tên hệ điều hành Go (`goos`)."""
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
    asset_name = f"fbchat-bridge-e2ee-{goos}-{goarch}"
    if goos == "windows":
        asset_name += ".exe"
    return asset_name, goos


def _configured_digest(ns: Any) -> str | None:  # Đọc SHA-256 từ biến môi trường nếu có.
    configured = os.environ.get("FBCHAT_E2EE_SHA256")
    if not configured:
        return None
    return _call_plain(
        ns, "_normalize_bridge_digest", normalize_bridge_digest, configured
    )


def _managed_digest(ns: Any) -> str:  # Lấy SHA-256 của bản bridge cho máy hiện tại.
    bname, _ = _call_plain(ns, "_platform_bridge_asset", platform_bridge_asset)
    _, digest = _call_ns(
        ns, "_release_version_and_digest", release_version_and_digest, bname
    )
    return digest


def _check_digest(
    path: Path, expected_sha256: str, ns: Any
) -> None:  # Đối chiếu SHA-256 của tệp bridge.
    actual_sha256 = _call_plain(ns, "_sha256_file", sha256_file, path)
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise BridgeChecksumMismatch(
            "Checksum SHA-256 của bridge không khớp checksum tin cậy."
        )


def verify_bridge_checksum(
    path: Path, *, explicit_binary: bool = False, _ns: Any = None
) -> None:  # Chọn mã băm tin cậy để kiểm tra bridge.
    """Đối chiếu SHA-256 file binary với checksum tin cậy."""
    ns = _ns_or_self(_ns)
    configured = _configured_digest(ns) if explicit_binary else None
    _check_digest(path, configured or _managed_digest(ns), ns)


def _is_managed_cache(path: Path, ns: Any) -> bool:  # Kiểm tra tệp có trỏ vào cache.
    cache = _call_ns(ns, "_bridge_cache_path", bridge_cache_path).absolute()
    if path == cache:
        return True
    try:
        return path.samefile(cache)
    except FileNotFoundError:
        return False


def bridge_launch_verifier(
    path: Path, *, source: str | None = None, _ns: Any = None
) -> Callable[[], None]:  # Tạo hàm xác minh bridge trước mỗi lần chạy.
    """Giữ nguồn và pin ban đầu, đọc lại đúng file trước mỗi lần chạy."""
    ns = _ns_or_self(_ns)
    path = path.absolute()
    if source is None:
        candidate, origin = _call_ns(
            ns, "_bridge_binary_for_use", bridge_binary_for_use
        )
        source = origin if path == candidate.absolute() else "override"
    expected = _managed_digest(ns) if source == "cache" else _configured_digest(ns)

    def verify() -> None:  # Kiểm tra độ mới và mã băm đã ghim nếu có.
        nonlocal expected
        try:
            if source == "source" and _call_ns(
                ns, "_source_bridge_is_stale", source_bridge_is_stale, path
            ):
                raise BridgeBinaryError(
                    f"Bridge E2EE tại {path} cũ hơn mã nguồn. Dừng bot và build lại: "
                    f"cd bridge-e2ee && go build -trimpath -o ../build/{path.name} ."
                )
            current = _configured_digest(ns)
            if current and expected and current != expected:
                raise BridgeBinaryError(
                    "Cấu hình SHA-256 đã đổi. Hãy khởi động lại bot."
                )
            # Đường dẫn tự chọn có thể trỏ vào cache qua symlink hoặc hard link.
            # Khi đã có pin, giữ nó cho cả những lần khởi động sau.
            if expected is None:
                expected = current
                if expected is None and _is_managed_cache(path, ns):
                    expected = _managed_digest(ns)
            if expected is not None:
                _check_digest(path, expected, ns)
        except (FileNotFoundError, PermissionError):
            raise
        except OSError as error:
            raise BridgeBinaryError(
                "Không đọc được binary hoặc mã nguồn bridge."
            ) from error

    return verify


def verify_managed_binary(
    path: Path, *, _ns: Any = None
) -> None:  # Xác minh bridge và cấp quyền chạy trên POSIX.
    """Xác minh binary cache và chuẩn hóa quyền thực thi trên POSIX."""
    ns = _ns_or_self(_ns)
    override_fn = getattr(ns, "_verify_bridge_checksum", None)
    if override_fn is not None:
        override_fn(path)
    else:
        verify_bridge_checksum(path, _ns=ns)
    if os.name != "nt":
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)


def release_asset(
    assets: object, release_tag: str, name: str, *, _ns: Any = None
) -> tuple[str, str | None]:  # Chọn đúng một tệp thuộc bản phát hành đã ghim.
    """Tìm đúng 1 asset đã pin trên GitHub Release và kiểm tra URL tải xuống."""
    ns = _ns_or_self(_ns)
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
    _call_plain(
        ns, "_validate_https_download_url", validate_https_download_url, download_url
    )
    parsed_url = urlparse(download_url)
    expected_path = (
        f"/{_BRIDGE_RELEASE_REPOSITORY}/releases/download/{release_tag}/{name}"
    )
    if parsed_url.hostname != "github.com" or unquote(parsed_url.path) != expected_path:
        raise RuntimeError("GitHub API trả về asset ngoài release đã pin.")
    github_digest = asset.get("digest")
    return download_url, str(github_digest) if github_digest else None


def verify_release_manifest(
    url: str, binary_name_val: str, expected_sha256: str, *, _ns: Any = None
) -> None:  # Đối chiếu SHA256SUMS với mã băm tin cậy.
    """Tải và kiểm tra file SHA256SUMS của release khớp checksum tin cậy."""
    ns = _ns_or_self(_ns)
    http_mod = getattr(ns, "httpx", httpx)
    manifest = bytearray()
    with http_mod.stream("GET", url, timeout=10, follow_redirects=True) as response:
        response.raise_for_status()
        for redirect in [*response.history, response]:
            _call_plain(
                ns,
                "_validate_https_download_url",
                validate_https_download_url,
                str(redirect.url),
            )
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
    if not hmac.compare_digest(digests.get(binary_name_val, ""), expected_sha256):
        raise RuntimeError("SHA256SUMS không khớp checksum tin cậy của bridge.")


def download_bridge(
    target_path: Path, *, verify_manifest: bool = False, _ns: Any = None
) -> None:  # Xác minh bản tải về trước khi thay tệp bridge.
    """Tải bridge từ GitHub Release đã pin, đối chiếu SHA-256 và thay thế nguyên tử."""
    ns = _ns_or_self(_ns)
    http_mod = getattr(ns, "httpx", httpx)
    logger = logging.getLogger("fbchat")
    bname, goos = _call_plain(ns, "_platform_bridge_asset", platform_bridge_asset)
    release_version, expected_sha256 = _call_ns(
        ns, "_release_version_and_digest", release_version_and_digest, bname
    )

    logger.info(
        "Đang tải bridge E2EE %s từ release v%s...",
        bname,
        release_version,
    )

    release_tag = f"v{release_version}"
    api_url = (
        f"https://api.github.com/repos/{_BRIDGE_RELEASE_REPOSITORY}/releases/tags/"
        f"{release_tag}"
    )
    temporary_path: Path | None = None
    try:
        resp = http_mod.get(api_url, timeout=10, follow_redirects=True)
        resp.raise_for_status()
        for redirect in [*getattr(resp, "history", []), resp]:
            _call_plain(
                ns,
                "_validate_https_download_url",
                validate_https_download_url,
                str(redirect.url),
            )
        release_payload = resp.json()
        if (
            not isinstance(release_payload, dict)
            or release_payload.get("tag_name") != release_tag
        ):
            raise RuntimeError("GitHub API trả về release tag không khớp package.")
        assets = release_payload.get("assets")
        download_url, github_digest = _call_ns(
            ns, "_release_asset", release_asset, assets, release_tag, bname
        )
        if github_digest:
            github_sha256 = github_digest.lower().removeprefix("sha256:")
            if not hmac.compare_digest(github_sha256, expected_sha256):
                raise RuntimeError(
                    "Digest trên GitHub Release không khớp checksum trong package."
                )
        if verify_manifest:
            manifest_url, _ = _call_ns(
                ns, "_release_asset", release_asset, assets, release_tag, "SHA256SUMS"
            )
            _call_ns(
                ns,
                "_verify_release_manifest",
                verify_release_manifest,
                manifest_url,
                bname,
                expected_sha256,
            )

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
        with http_mod.stream(
            "GET", download_url, timeout=60, follow_redirects=True
        ) as response:
            response.raise_for_status()
            for redirect in [*response.history, response]:
                _call_plain(
                    ns,
                    "_validate_https_download_url",
                    validate_https_download_url,
                    str(redirect.url),
                )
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


def resolve_binary(*, _ns: Any = None) -> Path:  # Tìm bridge hoặc tải lại nếu cần.
    """Tìm binary bridge hợp lệ; xác minh checksum/freshness hoặc tự tải bản tin cậy."""
    ns = _ns_or_self(_ns)
    candidate, source = _call_ns(ns, "_bridge_binary_for_use", bridge_binary_for_use)
    candidate = candidate.absolute()
    if source != "cache":
        if not candidate.is_file():
            hint = " (do FBCHAT_E2EE_BIN chỉ định)" if source == "override" else ""
            raise FileNotFoundError(
                f"Không tìm thấy bridge binary tại {candidate}{hint}."
            )
        verify = bridge_launch_verifier(candidate, source=source, _ns=ns)
        verify()
        return candidate

    logger = logging.getLogger("fbchat")
    try:
        candidate.stat()
    except FileNotFoundError:
        logger.info("Không tìm thấy bridge tại %s, tiến hành tải tự động...", candidate)
    else:
        try:
            _call_ns(ns, "_verify_managed_binary", verify_managed_binary, candidate)
        except BridgeChecksumMismatch:
            logger.warning("SHA-256 của bridge cache không khớp, sẽ tải lại.")
        else:
            return candidate

    # download_bridge chỉ thay file cũ sau khi xác minh xong file tạm.
    try:
        _call_ns(ns, "_download_bridge", download_bridge, candidate)
    except Exception as error:
        raise FileNotFoundError(
            f"{error}\n"
            f"Vui lòng tự build: cd fbchat-v2/bridge-e2ee && go build -o ../build/{candidate.name} .\n"
            "Hoặc đặt FBCHAT_E2EE_BIN; source checkout chỉ tự tải khi có "
            "FBCHAT_E2EE_SHA256 tin cậy."
        ) from error
    return candidate


__all__ = [
    "_BRIDGE_RELEASE_REPOSITORY",
    "_MAX_BRIDGE_MANIFEST_SIZE",
    "_MAX_BRIDGE_SIZE",
    "_RELEASE_VERSION_PATTERN",
    "_SOURCE_BRIDGE_EMBED_PATTERNS",
    "_SOURCE_BRIDGE_MODULE_FILES",
    "_TRUSTED_DOWNLOAD_HOSTS",
    "BridgeBinaryError",
    "BridgeChecksumMismatch",
    "binary_name",
    "bridge_binary_for_use",
    "bridge_cache_path",
    "bridge_launch_verifier",
    "default_binary_path",
    "download_bridge",
    "expected_bridge_version",
    "expected_package_version",
    "is_source_checkout",
    "normalize_bridge_digest",
    "platform_bridge_asset",
    "release_asset",
    "release_version_and_digest",
    "resolve_binary",
    "sha256_file",
    "source_bridge_inputs",
    "source_bridge_is_stale",
    "validate_https_download_url",
    "verify_bridge_checksum",
    "verify_managed_binary",
    "verify_release_manifest",
]
