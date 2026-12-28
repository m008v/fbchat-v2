# Năm bot mẫu có thể chạy thử

Chọn một mẫu theo luồng cần thử. Mẫu 01 và 02 dùng MQTT, mẫu 03 dành cho E2EE, mẫu 04 chuyển tin nhắn tới webhook và mẫu 05 dùng lệnh cùng middleware. Chạy từng mẫu riêng để các bot không trả lời lẫn nhau.

## Lấy đúng mã nguồn v{{version}} {#examples-setup}

Các script nằm trong thư mục `examples/` của repository. Kích hoạt [môi trường Python riêng](#install), lấy mã nguồn theo tag rồi cài gói cùng phiên bản từ PyPI. Chạy các lệnh tiếp theo ở thư mục gốc của bản vừa tải.

```bash
git clone --depth 1 --branch v{{version}} {{repo}}.git
cd fbchat-v2
python -m pip install "fbchat-v2=={{version}}"
```

| Mẫu | Nguồn phiên | Cần chuẩn bị |
| --- | --- | --- |
| [01](#examples-echo), [02](#examples-group) | Biến môi trường `FB_COOKIES` | ID nhóm thử nghiệm dạng số trong `FB_THREAD_ID`. |
| [03](#examples-e2ee) | `FB_COOKIES` | [Go bridge](#e2ee-setup) và `FB_CHAT_JID`. |
| [04](#examples-webhook), [05](#examples-framework) | Phiên mã hóa của [CLI](#cli) | Go bridge và các gói bổ sung tương ứng bên dưới. |

> [!WARNING]
> Dùng tài khoản thử nghiệm trong các cuộc trò chuyện đã được người tham gia đồng ý. Mẫu 04 và 05 không lọc theo `FB_THREAD_ID`. Mẫu 04 có thể chuyển tiếp nội dung từ các cuộc trò chuyện khác. Nạp [cookie và khóa](#security) qua môi trường chạy, tránh ghi vào script hoặc lịch sử lệnh.

## 01. Lặp lại tin nhắn trong một nhóm {#examples-echo}

Sau khi đặt `FB_COOKIES` và `FB_THREAD_ID`, chạy [01_echo_bot.py]({{source}}/examples/01_echo_bot.py).

```bash
python examples/01_echo_bot.py
```

Từ một tài khoản khác, gửi một dòng ngắn vào nhóm đã chọn. Kiểm tra bot nhận qua [MQTT](#mqtt) và gửi lại nguyên văn. [Bộ lọc dùng chung]({{source}}/examples/_common.py) bỏ qua tin do bot gửi, tin thiếu ID hoặc người gửi, tin trống và nội dung dài hơn 2.000 ký tự.

## 02. Quản lý nhóm và mở bình chọn {#examples-group}

Giữ cấu hình của mẫu 01 và thêm `FB_ADMIN_ID` là ID dạng số của người điều khiển, khác tài khoản chạy bot. Chạy [02_group_manager.py]({{source}}/examples/02_group_manager.py).

```bash
python examples/02_group_manager.py
```

1. Từ tài khoản quản trị đã cấu hình, gửi `/members An` để tìm tối đa 20 thành viên theo tên. Dùng `/nick ID An` với ID thật nếu muốn [đổi biệt danh](#threads-customize) cho thành viên đã đồng ý.
2. Gửi `/poll ☕ | Espresso | Latte`. Câu hỏi nhận từ hai đến sáu lựa chọn khác nhau.
3. Thành viên gửi `1` rồi `2` để đổi phiếu. Kiểm tra `/results` chỉ tính lựa chọn mới nhất. Tài khoản quản trị gửi `/close` để kết thúc.

Bot lưu một cuộc bình chọn trong RAM cho tối đa 1.000 người bỏ phiếu. Khi khởi động lại, kết quả sẽ mất.

## 03. Trả lời tin nhắn E2EE {#examples-e2ee}

Đặt `FB_COOKIES` và sao chép đúng `data.chatJid` từ [sự kiện E2EE](#e2ee-listener) vào `FB_CHAT_JID`. Không ghép thêm hậu tố vào ID nhóm để đoán JID. Cài bridge cùng phiên bản nếu chưa có rồi chạy [03_e2ee_bot.py]({{source}}/examples/03_e2ee_bot.py).

```bash
fbchat bridge install
python examples/03_e2ee_bot.py
```

Chờ `E2EE READY` rồi dùng tài khoản khác gửi `/ping` để nhận `pong` hoặc `/echo hello` để nhận `hello` trong cùng cuộc trò chuyện. Nếu `deliveryStatus` là `unknown`, kiểm tra phía nhận trước khi gửi lại để tránh trùng tin.

## 04. Chuyển tin nhắn tới webhook {#examples-webhook}

Đặt `FB_WEBHOOK_URL` trỏ tới dịch vụ HTTPS được phép nhận tin nhắn. Bot và bên nhận phải dùng chung `FB_WEBHOOK_SECRET` dài ít nhất 32 byte sau khi mã hóa UTF-8. [04_webhook_bot.py]({{source}}/examples/04_webhook_bot.py) đọc phiên từ `.state/session.enc` theo mặc định. Bỏ qua `fbchat login` nếu đã có phiên hợp lệ.

```bash
python -m pip install "fbchat-v2[encrypted-storage,webhook]=={{version}}"
fbchat bridge install
fbchat login
python examples/04_webhook_bot.py
```

Để chạy với Redis, thêm `redis-storage` vào danh sách gói bổ sung khi cài rồi đặt `FB_REDIS_URL`. Nếu chạy cục bộ không có Redis, để trống biến này.

Kiểm tra `/healthz`, `/livez` và `/metrics` tại `127.0.0.1:8765`, sau đó gửi một tin thử. Xác minh [chữ ký webhook](#webhooks) ở bên nhận trước khi xử lý nội dung. Giữ cổng này trong mạng riêng vì cùng máy chủ còn nhận `POST /reply`.

## 05. Chạy lệnh với BotRouter {#examples-framework}

[05_framework_bot.py]({{source}}/examples/05_framework_bot.py) dùng lại phiên của mẫu 04 nếu chạy từ cùng thư mục. Khi đã có phiên hợp lệ, bỏ qua `fbchat login`.

> [!NOTE]
> Đặt `FB_ADMIN_IDS` thành danh sách ID phân cách bằng dấu phẩy trước khi chạy. Nếu bỏ trống, mẫu này cho phép mọi người gửi lệnh `/status` để xem trạng thái kết nối và số tin đã nhận, đã gửi.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat bridge install
fbchat login
python examples/05_framework_bot.py
```

Thử `/p`, bí danh của `/ping`. Bot bật trạng thái đang nhập, thả 👍 và trả lời `pong`. Sau đó thử `/echo hello`, gửi ảnh hoặc thả ❤️ để kiểm tra từng [hàm xử lý sự kiện](#bot). Dùng một ID ngoài danh sách để xác nhận `/status` không trả số liệu.
