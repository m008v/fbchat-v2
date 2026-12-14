# fbchat-v2 v2.4.1

## Xác nhận tin nhắn

`@bot.on_read_receipt()` chỉ nhận xác nhận đã đọc. Đăng ký
`@bot.on_event("delivery_receipt")` cho tin E2EE đã giao và
`@bot.on_event("played_receipt")` cho nội dung đã mở.

- Mỗi lượt xác nhận E2EE chỉ xét 256 phần tử đầu của `messageIds`, giữ tối đa
  64 ID hợp lệ khác nhau theo thứ tự xuất hiện trong `ctx.event.message_ids`.
  Router bỏ ID chứa ký tự điều khiển ASCII (kể cả `DEL`) và cắt khoảng
  trắng hai đầu trước khi loại trùng.
  Handler cũ vẫn lấy ID đầu tiên qua `ctx.event.message_id`.
- Bot mặc định bỏ qua xác nhận từ thiết bị của chính tài khoản. Khi bật
  `include_self_events=True`, dùng `ctx.event.receipt_type` để nhận biết
  `sender`, `read-self` và `played-self`.
- Tin thường giữ mốc đã đọc `watermark_ts` và có `receipt_type="read"`.

## Thay đổi khác từ 2.4.0

- Các luồng MQTT và E2EE kế thừa proxy của `AccountTransport` và kiểm tra
  phiên tài khoản trước khi kết nối.
- `E2EESendAPI` hỗ trợ `async with`, `aconnect`, `asend`, `asend_to_user`,
  `areply` và `aclose`. Các hàm đồng bộ vẫn dùng được.
- Nâng Go bridge và Docker build lên Go `1.26.12` cùng `golang.org/x/net v0.64.0`
  để khắc phục các cảnh báo bảo mật `net/http` (`GO-2026-7049`, `GO-2026-7051`,
  `GO-2026-7052`).

Khi chỉ định `FBCHAT_E2EE_BIN` hoặc `binary_path`, hãy dùng Go bridge
`2.4.1` cùng phiên bản với gói Python.
