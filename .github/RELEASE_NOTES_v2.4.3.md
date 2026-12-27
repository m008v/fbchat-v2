# fbchat-v2 v2.4.3

## Gửi tin qua HTTP

- `send()` và `send_blocking()` chỉ báo thành công khi
  `payload.actions[0].message_id` hợp lệ và phản hồi không báo lỗi.
  Nếu máy chủ báo lỗi ở cấp gốc hoặc trong `payload`, cả hai hàm trả
  `error=1` dù HTTP trả 200 và có ID tin nhắn. JSON sai cấu trúc cũng trả lỗi.
- `attachmentID` nhận một ID hoặc danh sách ID không rỗng. Mỗi ID phải là
  số nguyên dương hoặc chuỗi có ít nhất một ký tự khác khoảng trắng.
  ID không hợp lệ gây `ValueError` trước khi gửi yêu cầu.

## Kết nối và nhận tin

- Nếu sequence cũ hoặc sai định dạng, MQTT giữ `syncToken`, sequence và
  bộ đếm thử lại trước đó. Listener vẫn chuyển các tin hợp lệ trong cùng gói.
- Khi dừng listener E2EE, `wait_until_connected()` trả `False` ngay.
  Nếu bước khởi động đã báo lỗi, hàm ném lại ngoại lệ gốc. Bot mẫu vẫn
  dừng được khi tất cả worker mặc định đang chờ kết nối.
- Python đóng các pipe khi bridge dừng, khởi động thất bại hoặc được
  watchdog thay thế. Các HTTP client do thư viện tạo đóng socket khi
  bắt tay SOCKS5 hoặc thiết lập TLS qua proxy này thất bại hay bị hủy.
- Thư viện xử lý cookie theo API hiện hành của HTTPX và dùng callback v2
  trên Paho 2.x. Paho 1.6.1 vẫn được hỗ trợ.

## Khi nâng cấp

Dùng Go bridge `2.4.3` cùng phiên bản với gói Python. Nếu dùng bản cài từ
PyPI và để thư viện quản lý bridge, chạy `fbchat bridge install` sau khi
nâng cấp. Nếu chỉ định `FBCHAT_E2EE_BIN` hoặc `binary_path`, hãy thay
binary và cập nhật `FBCHAT_E2EE_SHA256` nếu đã cấu hình.

Nếu bridge trả `deliveryStatus="unknown"` vì thiếu ACK, **đừng tự động
gửi lại**. Hãy kiểm tra cuộc trò chuyện trước để tránh gửi trùng.
Với tin văn bản E2EE, máy khách có thể tạo `messageId` trước khi nhận ACK.
