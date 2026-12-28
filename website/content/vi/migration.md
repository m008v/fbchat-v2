# Nâng cấp lên v{{version}}

Giữ bản sao riêng của tệp phiên, khóa và trạng thái thiết bị trước khi đổi phiên bản. Dừng worker cũ trước khi chạy worker mới với cùng tài khoản. Chọn mục ứng với phiên bản đang dùng.

## Từ v2.4.x lên v{{version}} {#migration-v24}

Trong môi trường của bot mẫu, nâng cấp gói Python rồi cài bridge tương ứng. Nếu dự án có `requirements.txt` hoặc lockfile, cập nhật phiên bản đã ghim tại đó để lần triển khai sau không quay về bản cũ.

Các lệnh sau dành cho bridge do CLI quản lý. Nếu bạn dùng `FBCHAT_E2EE_BIN`, thay tệp và cập nhật `FBCHAT_E2EE_SHA256` nếu đã đặt. Với biến này, `bridge install` chỉ kiểm tra tệp được chỉ định. Nếu ứng dụng truyền `binary_path=`, hãy thay đúng tệp đó và [kiểm tra RPC trực tiếp](#e2ee-setup-method-2-compile-from-source) vì `doctor` không đọc tham số trong mã ứng dụng.

```bash
python -m pip install --upgrade "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
fbchat doctor
```

- Giữ các extra đang dùng, chẳng hạn `webhook` và `redis-storage`. Với bot chỉ dùng HTTP, nâng cấp gói cơ bản và bỏ bước bridge.
- Khi nâng từ trước v2.4.2 và có relay Redis, xử lý hết lệnh đang chờ rồi đổi đồng thời [ingress và worker](#webhooks-redis) sang cùng giao thức hàng đợi.
- Kiểm tra cả nhánh `error=1` của HTTP và `deliveryStatus="unknown"` của bridge. Mã HTTP 200 hoặc một ID riêng lẻ chưa đủ để kết luận thành công.

## Từ v2.3.x {#migration-v23}

Dùng cùng phiên bản cho gói `fbchat-v2` và bridge. Với mã tự quản lý kết nối, chờ [readiness](#e2ee-listener-start) trước khi gửi và tạo listener mới sau khi dừng. Nếu chuyển sang [BotRouter](#bot-routing), chuyển từng lệnh một và gỡ nhánh trả lời cũ tương ứng để tránh hai phản hồi.

Đối chiếu bộ xử lý biên nhận. Phân biệt `delivery_receipt`, `read_receipt` và `played_receipt`. Nếu dùng sender E2EE độc lập trong coroutine, chọn `async with` và `await sender.asend(...)`.

## Từ v2.1 hoặc v2.2 {#migration-v2-1-v2-2-api-checklist}

| Mã cũ | Việc cần làm |
| --- | --- |
| Gọi `dataGetHome(...)` trực tiếp | Đưa vào hàm `async`, thêm `await` và kiểm tra `None` |
| Import `func_async` hoặc `func_sync` | Dùng `await module.func(...)` cho feature tương ứng |
| Gọi `SendAPI.send(...)` trong mã đồng bộ | Dùng `await sender.send(...)` trong loop hoặc `send_blocking(...)` ở biên đồng bộ |
| Chờ listener trong callback | Chạy `connect_mqtt()` bằng task riêng và chuyển sự kiện về [hàng đợi](#mqtt-consume) |
| Tạo client cho mỗi thao tác | Chia sẻ [AsyncClient](#httpx-client) giữa các hàm nhận `client=` trong cùng tài khoản |

## Kiểm tra sau nâng cấp {#migration-verify}

Chạy [kiểm tra import](#install-check-import-capability) và bộ test của ứng dụng. Với E2EE, kiểm tra một lượt [ping và pong](#first-bot-run) rồi dừng bot. Chỉ mở lại các worker còn lại sau khi xác nhận không có phản hồi trùng. Nếu phải quay lại, khôi phục đồng bộ gói, bridge, cấu hình và dữ liệu tương thích. Đối soát các thao tác ghi còn dang dở trước khi chạy tiếp.
