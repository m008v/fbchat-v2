# fbchat-v2 v2.4.0

Bản này biến `MessengerBot` thành bot framework hoàn chỉnh với `BotRouter`,
`BotContext`, middleware và xử lý sự kiện đa dạng cho cả Messenger thường lẫn
E2EE. Tầng Go bridge được tách gọn thành năm module đơn trách nhiệm và
`WebhookAdapter` hỗ trợ chạy phân tán đa worker qua Redis cùng cơ chế retry
outbound.

## Thay đổi chính

- Thêm `BotRouter`, `BotContext`, `BotEvent`, `BotAttachment` và `EventKind`:
  hỗ trợ lệnh `@bot.command` (alias, prefix, lọc kênh `e2ee_only`/`regular_only`,
  `allowed_senders`), chuỗi middleware kiểu onion, sub-router (`include_router`),
  multi-handler `on_message` tương thích ngược 100%, chuẩn hóa event
  attachment/reaction/edit/unsend/typing/read receipt và trọn bộ action mức cao
  (`react`, `edit_message`, `unsend_message`, `send_typing`, `mark_read`,
  `send_image`, `send_file`, `send_audio`, `send_video`, `send_sticker`,
  `download_attachment`).
- Tách `_listening_e2ee.py` thành năm module đơn trách nhiệm
  (`_bridge_redaction`, `_bridge_errors`, `_bridge_binary`, `_bridge_process`,
  `_bridge_watchdog`) với facade `_listening_e2ee` giữ nguyên toàn bộ chữ ký cũ.
- Nâng cấp `WebhookAdapter` chạy phân tán đa worker qua Redis: kho
  `reply_token` mã hóa Fernet dùng một lần nguyên tử (`GETDEL`), relay `/reply`
  cross-worker và stateless ingress, chống trùng event khi failover lease,
  `WebhookRetryPolicy` (backoff mũ, jitter, `Retry-After`, header
  `X-Fbchat-Delivery`, giới hạn đồng thời), route `GET /livez`
  (`BotManager.liveness()`) và bộ đếm Prometheus/OTel `fbchat_webhook_*`.
- Tài liệu tiếng Việt và tiếng Anh có tại [tài liệu song ngữ](https://nqminkhuy.com/fbchat/).

## Cài đặt

```bash
python -m pip install --upgrade "fbchat-v2[encrypted-storage]==2.4.0"
fbchat bridge install
```

Nếu đang dùng `FBCHAT_E2EE_BIN` hoặc `binary_path`, cập nhật đường dẫn sang
bridge `2.4.0`. Các gói Python nhúng đúng SHA-256 của năm binary trong release
này. [Hướng dẫn chạy bot](https://github.com/m008v/fbchat-v2/blob/v2.4.0/docs/getting-started/quickstart.md)
