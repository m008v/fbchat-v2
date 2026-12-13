"""
Đường dẫn file:
  src/_messaging/__init__.py

Mục đích:
  - Export toàn bộ tính năng nhắn tin, lắng nghe của Messenger.

Cách hoạt động:
  - Nạp dependency/guard cần thiết, thực hiện các async HTTP requests tới API nội bộ hoặc GraphQL của Facebook.
  - Các thao tác request đều phải thông qua httpx.AsyncClient và module _core._utils để bảo đảm an toàn kết nối.
  - Payload gửi đi/nhận về được xử lý JSON cẩn thận, bắt lỗi try-except đầy đủ để tránh crash hệ thống.

File liên quan:
  - src/main.py và các entrypoint khác.
  - Phụ thuộc vào _core._session, _core._utils để khởi tạo và thao tác HTTP.

Author: @m008v (MinhHuyDev)
"""

__all__ = [
    "_attachments",
    "_bot",
    "_bridge_actions",
    "_bridge_binary",
    "_bridge_errors",
    "_bridge_process",
    "_bridge_redaction",
    "_bridge_watchdog",
    "_changeTheme",
    "_createNotes",
    "_editMessage",
    "_listening",
    "_listening_e2ee",
    "_mqtt_proxy",
    "_reactions",
    "_reconnect",
    "_router",
    "_send",
    "_send_e2ee",
    "_unsend",
    "_webhook_store",
    "_message_requests",
]
