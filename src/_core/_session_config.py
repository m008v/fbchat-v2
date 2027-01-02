"""Vị trí phiên và khóa dùng chung cho CLI và bot mẫu."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from _core._permissions import create_private_json_file
from _core._storage import EncryptedFileSessionStorage, SessionStorageError


def _key_path(session_path: Path) -> Path:  # Xác định tệp khóa theo đường dẫn phiên.
    if os.name == "nt":
        config = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    identity = hashlib.sha256(
        os.path.normcase(str(session_path)).encode("utf-8")
    ).hexdigest()
    return config / "fbchat-v2" / "keys" / f"{identity}.json"


def open_session_storage(
    *, create_key: bool = False
) -> EncryptedFileSessionStorage:  # Mở kho phiên với khóa từ môi trường hoặc tệp.
    session_path = Path(
        os.environ.get("FB_SESSION_FILE") or ".state/session.enc"
    ).resolve()
    key = os.environ.get("FB_SESSION_KEY")
    if key:
        return EncryptedFileSessionStorage(session_path, key=key)

    key_path = _key_path(session_path)
    if create_key and not key_path.exists():
        if session_path.exists():
            raise SessionStorageError(
                "Phiên đã có nhưng thiếu khóa. Khôi phục khóa hoặc cấp FB_SESSION_KEY."
            )
        from cryptography.fernet import Fernet

        create_private_json_file(
            key_path, {"key": Fernet.generate_key().decode("ascii")}
        )

    try:
        with key_path.open("rb") as handle:
            data = handle.read(1025)
    except FileNotFoundError:
        raise SessionStorageError("Chưa có khóa phiên. Chạy fbchat login.") from None
    except OSError:
        raise SessionStorageError("Không đọc được file khóa phiên.") from None
    if len(data) > 1024:
        raise SessionStorageError("File khóa phiên vượt kích thước cho phép.")
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        raise SessionStorageError("File khóa phiên sai định dạng.") from None
    if not isinstance(record, dict) or not isinstance(key := record.get("key"), str):
        raise SessionStorageError("File khóa phiên thiếu khóa Fernet.")
    return EncryptedFileSessionStorage(session_path, key=key)
