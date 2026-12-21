"""
Shared type definitions cho toàn bộ fbchat-v2 codebase.

Cung cấp TypedDict và type aliases cho các cấu trúc dữ liệu phổ biến:
- DataFB: Session data từ Facebook
- SuccessResponse / ErrorResponse: Chuẩn hoá return shape
- RequestKwargs: Cấu trúc dict cho HTTP transport dùng chung
"""

from __future__ import annotations

from typing import Any, TypedDict

from _core._http import TimeoutValue


class DataFB(TypedDict):
    """Session data trả về từ ``dataGetHome()``.

    Chứa tất cả thông tin session cần thiết để gọi Facebook API.
    """

    fb_dtsg: str
    fb_dtsg_ag: str
    jazoest: str
    hash: str
    sessionID: str
    FacebookID: str
    clientRevision: str
    cookieFacebook: str


class _SuccessResponseOptional(TypedDict, total=False):
    payload: dict[str, Any]
    messages: str
    data: dict[str, Any]


class SuccessResponse(_SuccessResponseOptional):
    """Chuẩn response khi thành công — ``{"success": 1, ...}``."""

    success: int  # always 1


class _ErrorResponseOptional(TypedDict, total=False):
    payload: dict[str, Any]
    messages: str


class ErrorResponse(_ErrorResponseOptional):
    """Chuẩn response khi lỗi — ``{"error": 1, ...}``."""

    error: int  # always 1


class _RequestKwargsOptional(TypedDict, total=False):
    timeout: TimeoutValue


class RequestKwargs(_RequestKwargsOptional):
    """Cấu trúc dict trả về từ ``mainRequests()`` cho HTTP transport dùng chung."""

    headers: dict[str, str]
    url: str
    data: dict[str, Any]
    cookies: dict[str, str]
    verify: bool


class _LoginSuccessPayloadOptional(TypedDict, total=False):
    cookiesKeyValueList: list[dict[str, Any]]


class LoginSuccessPayload(_LoginSuccessPayloadOptional):
    """Payload khi đăng nhập thành công."""

    setCookies: str
    accessTokenFB: str


class LoginErrorPayload(TypedDict):
    """Payload khi đăng nhập thất bại."""

    title: str
    description: str
    error_subcode: int | None
    error_code: int | None
    fbtrace_id: str | None


class AttachmentResult(TypedDict):
    """Kết quả upload attachment."""

    attachmentID: str
    attachmentUrl: str
    attachmentType: str
    attachmentDataSend: dict[str, Any]
