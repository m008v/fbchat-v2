"""
Đường dẫn file:
  src/_core/_storage.py

Mục đích:
  - Cung cấp class xử lý lưu trữ, đọc/ghi cookie (vào JSON hoặc biến môi trường).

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

import asyncio
import hmac
import json
import os
import tempfile
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._permissions import _sync_directory, set_private_file_permissions

if TYPE_CHECKING:
    from redis.asyncio import Redis


class SessionStorage(ABC):
    @abstractmethod
    def load(self) -> str | None:  # Đọc cookie hiện có trong kho phiên.
        """Đọc cookie hoặc trả về None."""

    @abstractmethod
    def save(self, cookies: str) -> None:  # Lưu cookie mới vào kho phiên.
        """Lưu cookie."""

    @abstractmethod
    def clear(self) -> None:  # Xóa cookie khỏi kho phiên.
        """Xóa cookie đã lưu."""


class FileSessionStorage(SessionStorage):
    """JSON storage ghi atomically để tránh file bị cắt khi tiến trình dừng đột ngột."""

    def __init__(
        self, filepath: str = "config.json", key: str = "cookies"
    ) -> None:  # Chọn tệp JSON và tên trường lưu cookie.
        self.filepath = Path(filepath)
        self.key = key

    def _read_data(self) -> dict[str, Any]:  # Dùng dict rỗng nếu thiếu tệp cấu hình.
        """Chỉ khởi tạo cấu hình trống khi file chưa tồn tại."""
        try:
            with self.filepath.open("r", encoding="utf-8-sig") as file_handle:
                data = json.load(file_handle)
        except FileNotFoundError:
            return {}
        except OSError:
            raise SessionStorageError("Không đọc được file cấu hình phiên.") from None
        except (ValueError, RecursionError):
            raise SessionStorageError("File cấu hình phiên sai định dạng.") from None
        if not isinstance(data, dict):
            raise SessionStorageError("Cấu hình phiên phải là một đối tượng JSON.")
        return data

    def _write_data(self, data: dict[str, Any]) -> None:  # Ghi JSON qua tệp tạm.
        temporary_path: Path | None = None
        try:
            self.filepath.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.filepath.parent,
                prefix=f".{self.filepath.name}.",
                suffix=".tmp",
                delete=False,
            ) as file_handle:
                temporary_path = Path(file_handle.name)
                json.dump(data, file_handle, indent=2, ensure_ascii=False)
                file_handle.write("\n")
                file_handle.flush()
                os.fsync(file_handle.fileno())
            set_private_file_permissions(temporary_path)
            os.replace(temporary_path, self.filepath)
            temporary_path = None
        except OSError:
            raise SessionStorageError("Không ghi được file cấu hình phiên.") from None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    raise SessionStorageError(
                        "Không ghi được cấu hình phiên và không xóa được file tạm."
                    ) from None

    def load(self) -> str | None:  # Lấy cookie dạng chuỗi từ tệp JSON.
        try:
            value = self._read_data().get(self.key)
        except SessionStorageError:
            return None
        return value if isinstance(value, str) and value else None

    def save(self, cookies: str) -> None:  # Ghi cookie và giữ các trường JSON khác.
        if not isinstance(cookies, str) or not cookies.strip():
            raise ValueError("Cookie lưu vào storage phải là chuỗi không rỗng.")
        data = self._read_data()
        data[self.key] = cookies
        self._write_data(data)

    def clear(self) -> None:  # Xóa riêng trường cookie trong tệp JSON.
        data = self._read_data()
        if self.key not in data:
            return
        del data[self.key]
        self._write_data(data)


class EnvSessionStorage(SessionStorage):
    """Storage dựa trên biến môi trường của tiến trình hiện tại."""

    def __init__(self, env_var: str = "FB_COOKIES") -> None:  # Chọn biến lưu cookie.
        self.env_var = env_var

    def load(self) -> str | None:  # Đọc cookie từ môi trường tiến trình.
        return os.environ.get(self.env_var)

    def save(self, cookies: str) -> None:  # Gán cookie cho biến môi trường.
        if not isinstance(cookies, str) or not cookies.strip():
            raise ValueError("Cookie lưu vào storage phải là chuỗi không rỗng.")
        os.environ[self.env_var] = cookies

    def clear(self) -> None:  # Gỡ biến môi trường chứa cookie.
        os.environ.pop(self.env_var, None)


class SessionStorageError(RuntimeError):
    """Lỗi lưu trữ phiên được lọc, không mang key, cookie hoặc URI Redis."""


_SESSION_FIELDS = (
    "cookieFacebook",
    "FacebookID",
    "fb_dtsg",
    "fb_dtsg_ag",
    "jazoest",
    "hash",
    "sessionID",
    "clientRevision",
)
_MAX_SESSION_BYTES = 64 * 1024
_MAX_CIPHERTEXT_BYTES = 2 * _MAX_SESSION_BYTES


class _SessionCipher:
    def __init__(
        self, key: bytes | str, *, scope: str
    ) -> None:  # Khởi tạo Fernet theo phạm vi phiên.
        try:
            from cryptography.fernet import Fernet, InvalidToken
        except ImportError:
            raise ImportError(
                "Cài fbchat-v2[encrypted-storage] để dùng kho phiên mã hóa."
            ) from None
        try:
            self._cipher = Fernet(key)
        except (TypeError, ValueError):
            raise ValueError("Cần khóa Fernet hợp lệ từ secret manager.") from None
        self._invalid_token = InvalidToken
        self._scope = scope

    def encode(self, session: Mapping[str, object]) -> bytes:  # Mã hóa trường cần lưu.
        fields = {
            field: value
            for field in _SESSION_FIELDS
            if isinstance(value := session.get(field), str) and value.strip()
        }
        if "cookieFacebook" not in fields:
            raise ValueError("Cần cookie không rỗng để lưu phiên.")
        payload = json.dumps(
            {"version": 1, "scope": self._scope, "session": fields},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > _MAX_SESSION_BYTES:
            raise SessionStorageError("Dữ liệu phiên vượt giới hạn lưu trữ.")
        return self._cipher.encrypt(payload)

    def decode(self, raw: bytes | str) -> dict[str, str]:  # Giải mã đúng phạm vi phiên.
        if not isinstance(raw, (bytes, str)) or len(raw) > _MAX_CIPHERTEXT_BYTES:
            raise SessionStorageError(
                "Bản ghi phiên có kích thước hoặc kiểu không hợp lệ."
            )
        try:
            payload = json.loads(self._cipher.decrypt(raw))
        except (self._invalid_token, ValueError, RecursionError):
            raise SessionStorageError("Không giải mã được bản ghi phiên.") from None
        if (
            not isinstance(payload, dict)
            or payload.get("version") != 1
            or payload.get("scope") != self._scope
        ):
            raise SessionStorageError("Bản ghi phiên sai định dạng hoặc sai phạm vi.")
        fields = payload.get("session")
        if (
            not isinstance(fields, dict)
            or not fields.get("cookieFacebook")
            or any(not isinstance(value, str) for value in fields.values())
        ):
            raise SessionStorageError("Bản ghi phiên thiếu cookie hoặc sai định dạng.")
        return {field: fields[field] for field in _SESSION_FIELDS if field in fields}


def _check_saved_cookie(
    current: dict[str, str] | None, expected_cookie: str
) -> None:  # Phát hiện cookie đã đổi hoặc phiên đã mất.
    if current is None or not hmac.compare_digest(
        current["cookieFacebook"].encode("utf-8"), expected_cookie.encode("utf-8")
    ):
        raise SessionStorageError("Cookie trong kho đã đổi hoặc bản ghi đã hết hạn.")


class EncryptedFileSessionStorage(SessionStorage):
    """Lưu phiên Fernet trong một file riêng, dành cho một tiến trình."""

    def __init__(
        self, filepath: str | Path, *, key: bytes | str
    ) -> None:  # Chuẩn bị tệp phiên mã hóa và khóa ghi.
        self.filepath = Path(filepath)
        self._codec = _SessionCipher(key, scope="file")
        self._lock = threading.Lock()

    def load_session(self) -> dict[str, str] | None:  # Giải mã phiên trong tệp.
        try:
            with self.filepath.open("rb") as handle:
                raw = handle.read(_MAX_CIPHERTEXT_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError:
            raise SessionStorageError("Không đọc được file phiên mã hóa.") from None
        return self._codec.decode(raw)

    def load(self) -> str | None:  # Lấy cookie từ tệp phiên mã hóa.
        session = self.load_session()
        return None if session is None else session["cookieFacebook"]

    def save_session(
        self, session: Mapping[str, object], *, expected_cookie: str | None = None
    ) -> None:  # Ghi phiên mã hóa rồi thay tệp cũ.
        raw = self._codec.encode(session)
        with self._lock:
            current = self.load_session()
            if expected_cookie is not None:
                _check_saved_cookie(current, expected_cookie)
            temporary_path: Path | None = None
            try:
                self.filepath.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=self.filepath.parent, suffix=".tmp", delete=False
                ) as handle:
                    temporary_path = Path(handle.name)
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                set_private_file_permissions(temporary_path)
                os.replace(temporary_path, self.filepath)
                temporary_path = None
                _sync_directory(self.filepath.parent)
            except (OSError, TimeoutError):
                raise SessionStorageError("Không ghi được file phiên mã hóa.") from None
            finally:
                if temporary_path is not None:
                    try:
                        temporary_path.unlink(missing_ok=True)
                    except OSError:
                        raise SessionStorageError(
                            "Lỗi khi ghi phiên, còn file mã hóa tạm cần dọn."
                        ) from None

    def save(self, cookies: str) -> None:  # Lưu riêng cookie vào tệp mã hóa.
        self.save_session({"cookieFacebook": cookies})

    def clear(self) -> None:  # Khóa thao tác ghi rồi xóa tệp phiên.
        with self._lock:
            try:
                self.filepath.unlink(missing_ok=True)
            except OSError:
                raise SessionStorageError("Không xóa được file phiên mã hóa.") from None

    async def asave_session(
        self, session: Mapping[str, object], *, expected_cookie: str | None = None
    ) -> None:  # Ghi tệp phiên trên luồng riêng.
        await asyncio.to_thread(
            self.save_session, session, expected_cookie=expected_cookie
        )


class RedisSessionStorage:
    """Lưu phiên mã hóa, hỗ trợ TTL. Caller quản lý vòng đời async Redis client."""

    def __init__(
        self,
        client: Redis,
        *,
        name: str,
        key: bytes | str,
        ttl_seconds: int | None = None,
    ) -> None:  # Đặt tên và thời hạn của phiên Redis.
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 128:
            raise ValueError("Cần tên Redis riêng cho tài khoản.")
        if ttl_seconds is not None and (
            type(ttl_seconds) is not int or ttl_seconds <= 0
        ):
            raise ValueError("TTL của phiên phải là số nguyên dương.")
        self._client = client
        self._name = f"fbchat-v2:session:{name.strip()}"
        self._ttl = ttl_seconds
        self._codec = _SessionCipher(key, scope=self._name)

    async def load_session(self) -> dict[str, str] | None:  # Giải mã phiên từ Redis.
        from redis.exceptions import RedisError

        try:
            raw = await self._client.get(self._name)
        except RedisError:
            raise SessionStorageError("Không đọc được phiên từ Redis.") from None
        return None if raw is None else self._codec.decode(raw)

    async def load(self) -> str | None:  # Lấy cookie của phiên trong Redis.
        session = await self.load_session()
        return None if session is None else session["cookieFacebook"]

    async def asave_session(
        self, session: Mapping[str, object], *, expected_cookie: str | None = None
    ) -> None:  # Dùng WATCH để tránh ghi đè phiên vừa đổi.
        from redis.exceptions import RedisError, WatchError

        raw = self._codec.encode(session)
        try:
            async with self._client.pipeline() as pipe:
                await pipe.watch(self._name)
                saved = await pipe.get(self._name)
                current = None if saved is None else self._codec.decode(saved)
                if expected_cookie is not None:
                    _check_saved_cookie(current, expected_cookie)
                pipe.multi()
                pipe.set(self._name, raw, ex=self._ttl)
                await pipe.execute()
        except WatchError:
            raise SessionStorageError(
                "Bản ghi Redis đã đổi trong lúc lưu phiên."
            ) from None
        except RedisError:
            raise SessionStorageError("Không ghi được phiên vào Redis.") from None

    async def save(self, cookies: str) -> None:  # Lưu riêng cookie đã mã hóa vào Redis.
        await self.asave_session({"cookieFacebook": cookies})

    async def clear(self) -> None:  # Xóa bản ghi phiên khỏi Redis.
        from redis.exceptions import RedisError

        try:
            await self._client.delete(self._name)
        except RedisError:
            raise SessionStorageError("Không xóa được phiên trong Redis.") from None
