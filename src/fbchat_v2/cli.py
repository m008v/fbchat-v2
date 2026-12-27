"""CLI cho Go bridge, phiên Facebook và bot mẫu."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import sys
import warnings
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path

import httpx

from ._core import __version__
from ._core._console import configure_utf8_console
from ._core._facebookLogin import loginFacebook
from ._core._http import _socks_hooks, normalize_proxy
from ._core._session import dataGetHome
from ._core._session_config import open_session_storage
from ._core._storage import SessionStorageError
from ._core._traffic import TransportError
from ._core._transport import AccountTransport
from ._messaging import _listening_e2ee as bridge
from ._messaging._bridge_binary import BridgeChecksumMismatch

_META_URL = "https://www.facebook.com/"


class CLIError(RuntimeError):
    """Thông báo cho người dùng có thể in mà không lộ dữ liệu phiên."""


def _verify_binary(path: Path, source: str) -> None:
    if not path.is_file():
        if source == "override":
            raise CLIError("Thiếu Go bridge tại đường dẫn FBCHAT_E2EE_BIN.")
        raise CLIError("Thiếu Go bridge. Chạy fbchat bridge install.")
    if source == "source" and bridge._source_bridge_is_stale(path):
        raise CLIError("Go bridge cũ hơn source. Build lại bridge của checkout.")
    bridge._verify_bridge_checksum(path, explicit_binary=source == "override")
    if os.name != "nt" and not os.access(path, os.X_OK):
        raise CLIError("Go bridge thiếu quyền thực thi.")


def _cached_bridge_is_valid(target: Path) -> bool:
    try:
        target.stat()
    except FileNotFoundError:
        return False
    try:
        bridge._verify_managed_binary(target)
    except BridgeChecksumMismatch:
        return False
    return True


def _install_bridge(_: argparse.Namespace) -> int:
    override = os.environ.get("FBCHAT_E2EE_BIN")
    try:
        if override:
            target = Path(override)
            _verify_binary(target, "override")
            print(f"Go bridge đã được cấu hình và khớp SHA-256 tại {target}")
            return 0

        target = bridge._bridge_cache_path()
        if _cached_bridge_is_valid(target):
            print(f"Go bridge đã có và khớp SHA-256 tại {target}")
            return 0
        bridge._download_bridge(target, verify_manifest=True)
    except RuntimeError as error:
        raise CLIError(str(error)) from None
    print(f"Đã cài Go bridge từ GitHub Release và đối chiếu SHA256SUMS tại {target}")
    return 0


def _report(ok: bool, label: str, detail: str) -> bool:
    status = "OK" if ok else "FAIL"
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        color = "32" if ok else "31"
        status = f"\x1b[{color}m{status}\x1b[0m"
    print(f"[{status}] {label} — {detail}")
    return ok


def _check_bridge() -> bool:
    try:
        path, source = bridge._bridge_binary_for_use()
        _verify_binary(path, source)
    except (RuntimeError, OSError) as error:
        detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        return _report(False, "Go bridge", detail)
    return _report(True, "Go bridge", f"Khớp SHA-256 tại {path}")


async def _probe_meta(proxy: str | None) -> None:
    proxy = normalize_proxy(proxy)
    async with httpx.AsyncClient(
        proxy=proxy, event_hooks=_socks_hooks(proxy), timeout=5, trust_env=False
    ) as client:
        await client.head(_META_URL)


async def _check_meta(proxy: str | None) -> bool:
    try:
        await asyncio.wait_for(_probe_meta(proxy), timeout=8)
    except (asyncio.TimeoutError, httpx.HTTPError, ValueError, ImportError) as error:
        return _report(
            False, "Meta HTTPS", f"Kết nối/TLS lỗi ({type(error).__name__})."
        )
    return _report(True, "Meta HTTPS", "Kết nối TLS tới www.facebook.com thành công.")


async def _check_session(network_ok: bool, proxy: str | None) -> bool:
    label = "Phiên Facebook (HTTP)"
    try:
        cookies = open_session_storage().load()
    except (SessionStorageError, ValueError) as error:
        return _report(False, label, str(error))
    except ImportError:
        return _report(False, label, "Cài fbchat-v2[encrypted-storage].")
    if not cookies:
        return _report(False, label, "Thiếu phiên đã lưu. Chạy fbchat login.")
    if not network_ok:
        return _report(False, label, "Chưa kiểm được phiên vì Meta HTTPS thất bại.")
    try:
        async with AccountTransport(proxy=proxy):
            session = await asyncio.wait_for(dataGetHome(cookies), timeout=10)
    except TransportError as error:
        if error.reason == "auth_required":
            return _report(False, label, "Meta yêu cầu xác thực lại hoặc checkpoint.")
        return _report(False, label, f"Meta chưa xác nhận được phiên ({error.reason}).")
    except (asyncio.TimeoutError, ValueError, httpx.HTTPError) as error:
        return _report(False, label, f"Không kiểm được phiên ({type(error).__name__}).")
    if session is None:
        return _report(
            False, label, "Meta chưa trả phiên hợp lệ. Kiểm tra lại đăng nhập."
        )
    _report(True, label, "Meta xác nhận phiên còn dùng được.")
    try:
        bridge._bridge_cookies(session["cookieFacebook"])
    except ValueError as error:
        return _report(False, "Cookie cho bot mẫu", f"{error} Chạy lại fbchat login.")
    return _report(True, "Cookie cho bot mẫu", "Đủ cookie cần thiết cho Go bridge.")


async def _doctor_checks() -> int:
    python_ok = _report(
        sys.version_info >= (3, 10),
        "Python",
        f"{sys.version.split()[0]} (yêu cầu từ 3.10)",
    )
    bridge_ok = _check_bridge()
    proxy = os.environ.get("FB_HTTP_PROXY") or None
    network_ok = await _check_meta(proxy)
    session_ok = await _check_session(network_ok, proxy)
    return 0 if all((python_ok, bridge_ok, network_ok, session_ok)) else 1


def _doctor(_: argparse.Namespace) -> int:
    return asyncio.run(_doctor_checks())


def _read_secret(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise CLIError("Cần terminal tương tác để nhập thông tin bí mật.") from None


def _read_otp() -> str:
    otp = _read_secret("Mã xác thực 2FA: ").strip().replace(" ", "")
    if re.fullmatch(r"[0-9]{6,8}", otp) is None:
        raise CLIError("Mã xác thực phải gồm 6 đến 8 chữ số.")
    return otp


async def _login_and_save(username: str, password: str) -> Path:
    proxy = os.environ.get("FB_HTTP_PROXY") or None
    result = await loginFacebook(username, password, proxies=proxy).main(
        otp_prompt=_read_otp
    )
    success = result.get("success")
    cookies = success.get("setCookies") if isinstance(success, dict) else None
    if not isinstance(cookies, str) or not cookies:
        raise CLIError(
            "Facebook chưa cấp phiên. Kiểm tra thông tin đăng nhập, mã 2FA "
            "hoặc hoàn tất xác thực do Facebook yêu cầu."
        )
    async with AccountTransport(proxy=proxy):
        session = await dataGetHome(cookies)
    if session is None:
        raise CLIError("Không xác minh được phiên mới với Facebook.")
    try:
        bridge._bridge_cookies(session["cookieFacebook"])
    except ValueError as error:
        raise CLIError(f"Chưa lưu phiên cho bot mẫu. {error}") from None
    storage = open_session_storage(create_key=True)
    await storage.asave_session(session)
    return storage.filepath


def _login(_: argparse.Namespace) -> int:
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise CLIError(
            "Cài fbchat-v2[encrypted-storage] để dùng fbchat login."
        ) from None
    if key := os.environ.get("FB_SESSION_KEY"):
        try:
            Fernet(key)
        except ValueError:
            raise CLIError("FB_SESSION_KEY cần là khóa Fernet hợp lệ.") from None
    username = input("Email, số điện thoại hoặc ID Facebook: ").strip()
    if not username:
        raise CLIError("Cần nhập tài khoản Facebook.")
    password = _read_secret("Mật khẩu Facebook: ")
    if not password:
        raise CLIError("Cần nhập mật khẩu Facebook.")
    path = asyncio.run(_login_and_save(username, password))
    print(f"Đã xác minh và lưu phiên mã hóa tại {path}")
    return 0


_STARTER_README = """# Bot Messenger E2EE

Chạy các lệnh sau trong môi trường Python đã cài fbchat-v2 kèm extra encrypted-storage.

```sh
fbchat bridge install
fbchat login
fbchat doctor
python bot.py
```

Đặt `FB_CHAT_JID` bằng JID hội thoại của bạn để bot trả lời `/ping`.
Chạy các lệnh từ thư mục này để dùng phiên mã hóa tại `.state/session.enc`.
"""


def _init(args: argparse.Namespace) -> int:
    target: Path = args.directory
    starter_files = {
        "bot.py": files("fbchat_v2")
        .joinpath("_starter.py")
        .read_text(encoding="utf-8"),
        "README.md": _STARTER_README,
        "requirements.txt": f"fbchat-v2[encrypted-storage]=={__version__}\n",
        ".gitignore": ".state/\n.env\n.venv/\n__pycache__/\n",
    }
    try:
        target.mkdir()
    except FileExistsError:
        raise CLIError(f"Đường dẫn đã tồn tại tại {target}") from None
    created_files: list[Path] = []
    try:
        for name, content in starter_files.items():
            path = target / name
            with path.open("x", encoding="utf-8", newline="\n") as handle:
                created_files.append(path)
                handle.write(content)
    except OSError:
        for path in created_files:
            path.unlink(missing_ok=True)
        target.rmdir()
        raise
    print(f"Đã tạo bot mẫu tại {target}. Xem README.md để chạy.")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fbchat", description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    bridge_parser = commands.add_parser("bridge", help="Quản lý Go bridge E2EE.")
    bridge_commands = bridge_parser.add_subparsers(dest="bridge_command", required=True)
    bridge_commands.add_parser("install", help="Tải và xác thực bridge.").set_defaults(
        handler=_install_bridge
    )
    commands.add_parser("doctor", help="Kiểm tra cài đặt và phiên.").set_defaults(
        handler=_doctor
    )
    commands.add_parser("login", help="Đăng nhập tương tác và lưu phiên.").set_defaults(
        handler=_login
    )
    init_parser = commands.add_parser("init", help="Tạo thư mục bot mẫu.")
    init_parser.add_argument("directory", type=Path, help="Thư mục dự án mới.")
    init_parser.set_defaults(handler=_init)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    configure_utf8_console()
    args = _parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except (EOFError, KeyboardInterrupt):
        print("Đã hủy thao tác.", file=sys.stderr)
        return 130
    except (CLIError, SessionStorageError) as error:
        print(f"Lỗi — {error}", file=sys.stderr)
    except TransportError as error:
        print(f"Facebook chưa cấp phiên dùng được ({error.reason}).", file=sys.stderr)
    except (OSError, RuntimeError, ValueError, ImportError) as error:
        print(f"Thao tác thất bại ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
