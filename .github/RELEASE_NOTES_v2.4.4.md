# fbchat-v2 v2.4.4

## Kết nối và nhận tin

- Khi MQTT nối lại, callback đến muộn từ kết nối cũ không còn làm thay đổi
  trạng thái của phiên mới. Nếu bạn ngắt kết nối lúc listener đang giải mã
  một tin, listener bỏ qua tin đó. Các tin đã vào hàng đợi vẫn đọc được.
- Nếu tiến trình bridge hoặc luồng ghi đã dừng, lệnh RPC mới báo lỗi ngay.
  Bridge cũng dọn các lệnh không thể mã hóa hoặc đưa vào hàng đợi.
- Khi bạn hủy `aconnect()` đúng lúc sender E2EE vừa bắt tay xong, sender
  đóng bridge của lần kết nối đó và ném lại `asyncio.CancelledError`.

## Theme, Notes và phiên đăng nhập

- `listThemes()` và `checkNote()` báo lỗi khi Facebook trả dữ liệu thiếu
  hoặc kèm lỗi GraphQL. Danh sách theme rỗng và `has_notes=False` vẫn hợp lệ.
- `recreateNote()` chỉ tạo note mới sau khi Facebook xác nhận đã xóa note cũ.
  Thư viện không tự gửi lại lệnh tạo hoặc xóa note nếu mất kết nối.
- Lỗi GraphQL của Theme và Notes không còn chứa trang HTML hoặc chuỗi lỗi
  HTTPX gốc. Thư viện che các trường phiên như `cookieFacebook` và `fb_dtsg`.
- Khi làm mới token, `AccountTransport` báo thời gian chờ tối đa 30 giây,
  kể cả khi phép tính thời gian có sai số làm tròn.

## Nâng cấp từ 2.4.3

Các import hiện tại của `BotRouter` và cách đăng ký handler vẫn dùng được.

```bash
python -m pip install --upgrade "fbchat-v2==2.4.4"
```

Nếu dùng E2EE, hãy dùng Go bridge `2.4.4` cùng phiên bản với gói Python.
Chạy `fbchat bridge install` nếu để thư viện quản lý bridge. Nếu tự đặt
`FBCHAT_E2EE_BIN` hoặc `binary_path`, hãy thay binary và cập nhật
`FBCHAT_E2EE_SHA256` nếu đã cấu hình.

Khi nhận `deliveryStatus="unknown"`, kiểm tra cuộc trò chuyện trước khi
gửi lại để tránh gửi trùng.
