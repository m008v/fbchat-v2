# fbchat-v2 v2.3.6

Bản này bổ sung CLI và Docker Compose để cài Go bridge và chạy bot Messenger
E2EE. `MessengerBot` và `BotManager` quản lý vòng đời bot, phiên và proxy theo
tài khoản.

## Thay đổi chính

- `fbchat bridge install` tự chọn một trong năm binary theo hệ điều hành và
  kiến trúc, kiểm tra SHA-256 rồi lưu vào cache. CLI có thêm `doctor`,
  `login` hỗ trợ 2FA và `init` tạo bot mẫu.
- HTTPX dùng chung connection pool HTTP/2. Tầng transport hỗ trợ proxy theo
  tài khoản, làm mới token theo tín hiệu hết hạn, tôn trọng `Retry-After`
  và dừng khi tài khoản cần xác thực.
- Kho phiên hỗ trợ Fernet trên file hoặc Redis. `BotManager` hỗ trợ shard
  theo tài khoản và lease Redis.
- Hook Prometheus và OpenTelemetry ghi số tin gửi/nhận, độ trễ RPC, reconnect,
  event bị loại và trạng thái kết nối, với dữ liệu đo tách khỏi nội dung chat.
- Extra `webhook` có mẫu chuyển tiếp event và nhận reply có chữ ký HMAC. Token
  reply hết hạn và chỉ dùng một lần.
- Tài liệu tiếng Việt và tiếng Anh có tại [tài liệu song ngữ](https://nqminkhuy.com/fbchat/).

## Cài đặt

```bash
python -m pip install --upgrade "fbchat-v2[encrypted-storage]==2.3.6"
fbchat bridge install
```

Nếu đang dùng `FBCHAT_E2EE_BIN` hoặc `binary_path`, cập nhật đường dẫn sang
bridge `2.3.6`. Các gói Python nhúng đúng SHA-256 của các binary trong release
này. [Hướng dẫn chạy bot](https://github.com/m008v/fbchat-v2/blob/v2.3.6/docs/getting-started/quickstart.md)
