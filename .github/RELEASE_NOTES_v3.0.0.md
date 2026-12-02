# fbchat-v2 3.0.0

- `MessengerBot` và `BotManager` chạy nhiều tài khoản, mỗi tài khoản có proxy
  và kho phiên riêng. Redis hỗ trợ điều phối lease giữa các worker.
- `BotMetrics` cung cấp số đo và hook OpenTelemetry. Extra `webhook` có
  `/healthz`, `/metrics` và ví dụ trả lời qua REST có chữ ký HMAC.
- CLI `fbchat` hỗ trợ cài bridge có kiểm tra SHA-256, chẩn đoán, đăng nhập 2FA
  và tạo project. Docker Compose đóng gói CLI, bridge và bot mẫu.
- Transport dùng HTTPX, có pool HTTP/2, refresh token theo phản hồi và lưu
  phiên Fernet dạng file hoặc Redis.

Bridge tùy chỉnh phải cùng phiên bản `3.0.0` với package. Cài
`fbchat-v2[encrypted-storage]` để dùng wizard lưu phiên, hoặc thêm
`webhook` nếu chạy adapter HTTP.

[Tài liệu song ngữ](https://m008v.github.io/fbchat-v2/)
