# CLI và biến môi trường

Lệnh `fbchat` đi cùng gói Python. Chạy `fbchat --help` để xem các lệnh, hoặc `python -m fbchat_v2.cli --help` nếu terminal chưa tìm thấy executable.

## Lệnh thường dùng {#cli-commands}

| Lệnh | Khi nào dùng | Kết quả |
| --- | --- | --- |
| `fbchat --version` | Kiểm tra môi trường | `fbchat {{version}}` |
| `fbchat init my-bot` | Tạo thư mục mới | Bot mẫu và `requirements.txt` ghim đúng phiên bản CLI |
| `fbchat bridge install` | Chuẩn bị E2EE | Kiểm tra tệp chỉ định, dùng lại cache hoặc tải bridge đúng phiên bản |
| `fbchat login` | Tạo hoặc thay phiên | Xác minh rồi lưu [phiên mã hóa](#session-login) |
| `fbchat doctor` | Kiểm tra trước khi chạy bot | Báo `OK` hoặc `FAIL` cho từng mục |

Lệnh thành công trả mã `0`. Kiểm tra thất bại hoặc lỗi vận hành trả `1`, sai cú pháp trả `2`, hủy trong lúc thực thi bằng `Ctrl+C` hoặc kết thúc nhập liệu sớm trả `130`.

## Đọc kết quả doctor {#cli-doctor}

Chạy trong đúng môi trường và thư mục sẽ chạy bot. Lệnh có gọi mạng. Đặt `NO_COLOR` nếu cần đọc kết quả trong log.

1. **Python** phải từ {{python}} trở lên. Nếu sai, kích hoạt lại đúng môi trường.
2. **Go bridge** kiểm tra tệp, SHA-256 và quyền thực thi. Xem [thứ tự tìm bridge](#e2ee-setup-binary-resolution-order) nếu đường dẫn khác dự kiến.
3. **Meta HTTPS** kiểm tra kết nối TLS tới `www.facebook.com`. Sửa DNS, chứng chỉ hoặc [proxy](#httpx-proxy) trước khi kết luận phiên đã hết hạn.
4. **Phiên Facebook (HTTP)** xác thực phiên đã lưu với Meta. Nếu bước mạng thất bại, phần này chưa kiểm chứng được.
5. **Cookie cho bot mẫu** chỉ được kiểm tra sau khi phiên hợp lệ. Bridge cần đủ `c_user`, `xs`, `datr` và `fr`.

> [!NOTE]
> Tất cả mục đều `OK` vẫn cần chờ [listener báo sẵn sàng](#e2ee-listener) để xác nhận bắt tay E2EE. Bot chỉ dùng HTTP có thể hoạt động khi chưa cài bridge.

## Cấu hình phiên và kết nối {#cli-environment}

Khai báo biến trong môi trường tiến trình hoặc qua kho bí mật của dịch vụ. CLI không tự đọc tệp `.env`. Sau khi đổi biến, khởi động lại tiến trình cần dùng giá trị mới.

| Biến | Phạm vi |
| --- | --- |
| `FB_SESSION_FILE`, `FB_SESSION_KEY` | Đường dẫn và khóa Fernet cho [phiên mã hóa](#session). Bot mẫu dùng cùng cấu hình với CLI |
| `FB_COOKIES` | Cookie cho `EnvSessionStorage` và ví dụ 01 đến 03. `doctor` đọc tệp phiên của CLI |
| `FB_HTTP_PROXY` | Proxy cho `login`, `doctor` và các bot truyền biến này cho transport. `bridge install` dùng cấu hình tải riêng |
| `FBCHAT_E2EE_BIN` | Đường dẫn tệp thực thi bridge, kể cả khi gọi `bridge install` |
| `FBCHAT_E2EE_SHA256` | SHA-256 tin cậy cho tệp thực thi đã chọn |

## Biến của bot và ví dụ {#cli-bots}

| Biến | Ai đọc và để làm gì |
| --- | --- |
| `FB_CHAT_JID` | [Bot đầu tiên](#first-bot-chat) và ví dụ 03 chọn hội thoại E2EE |
| `FB_THREAD_ID` | Ví dụ 01 và 02 chọn nhóm MQTT bằng ID số |
| `FB_ADMIN_ID` | Ví dụ 02 kiểm tra một người quản trị theo ID |
| `FB_ADMIN_IDS` | Ví dụ 05 đọc các ID cách nhau bằng dấu phẩy |
| `FB_WEBHOOK_URL`, `FB_WEBHOOK_SECRET` | Ví dụ 04 gửi sự kiện tới URL đã chọn và ký bằng khóa dùng chung |
| `FB_REDIS_URL` | Ví dụ 04 tùy chọn Redis để chuyển phản hồi giữa các worker |

Đặt biến quản trị chỉ có tác dụng khi mã bot thực sự kiểm tra người gửi. Xem [giới hạn theo lệnh](#bot-commands) trước khi cho bot thao tác với nhóm.
