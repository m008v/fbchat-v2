# Lịch sử phát hành

Các thay đổi ảnh hưởng trực tiếp tới mã bot trong nhánh 2.4. Để xem toàn bộ bản cũ và thay đổi nội bộ, mở [CHANGELOG.md]({{source}}/CHANGELOG.md). Xem [hướng dẫn nâng cấp](#migration) trước khi đổi phiên bản đang chạy.

## v2.4.3 · 28/12/2026 {#changelog-2-4-3}

- `send()` và `send_blocking()` từ chối ID tệp không hợp lệ và danh sách tệp rỗng trước khi gửi. Phản hồi báo lỗi hoặc sai cấu trúc vẫn trả lỗi dù có ID tin.
- MQTT giữ cặp sequence và token hợp lệ khi gói mới có sequence cũ hoặc sai định dạng. Các tin hợp lệ trong cùng gói vẫn được chuyển. Paho 2.x dùng callback v2 và Paho 1.6.1 vẫn được hỗ trợ.
- Dừng listener E2EE đánh thức tác vụ chờ kết nối. Python đóng pipe của bridge khi dừng, khởi động lỗi hoặc thay tiến trình. HTTP client do thư viện tạo đóng socket khi bắt tay SOCKS5 hoặc TLS qua proxy thất bại hay bị hủy.
- CI chạy pytest với `-W error` trên Linux và Windows. Phụ thuộc chạy bot giữ nguyên.

[Đọc ghi chú phát hành]({{repo}}/releases/tag/v2.4.3) · [Xem gói Python](https://pypi.org/project/fbchat-v2/2.4.3/)

## v2.4.2 · 21/12/2026 {#changelog-2-4-2}

Các lệnh gửi E2EE đồng thời giữ riêng người nhận và nội dung. Với tin thường qua bridge, thiếu ACK khớp ID tạm và ID máy chủ thì trạng thái là `unknown`. Bản này cũng cải thiện kiểm tra phiên, đọc checksum trong Docker và hoạt động khi có nhiều listener.

## v2.4.1 · 15/12/2026 {#changelog-2-4-1}

`E2EESendAPI` hỗ trợ `async with` và các hàm gửi bất đồng bộ. MQTT thêm proxy HTTP CONNECT và SOCKS5. Router phân biệt tin được giao, đã đọc và nội dung đã phát.

## v2.4.0 · 10/12/2026 {#changelog-2-4-0}

Bản này bổ sung [BotRouter](#bot), `BotContext`, middleware, [webhook nhiều worker](#webhooks-redis) và [kiểm tra liveness](#observability-probes). [BridgeActions](#bridge-actions) có thêm thao tác với tin nhắn và tệp qua `listener.actions`. [Ví dụ 05](#examples-framework) minh họa cách ghép các bộ xử lý lệnh và sự kiện.
