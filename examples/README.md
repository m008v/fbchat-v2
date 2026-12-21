# Chạy các bot mẫu

Chạy từ thư mục gốc repo với Python 3.10 trở lên. Chỉ thử trong hội thoại
mà những người tham gia đã đồng ý.

Mẫu 01-03 dùng `FB_COOKIES` và gói cơ bản như bên dưới. Mẫu 04 và 05 đọc
phiên mã hóa của CLI. Nếu chạy một trong hai mẫu này, bỏ qua bước đặt cookie
và làm theo lệnh cài ở mục tương ứng. Mẫu 03-05 cần
[Go bridge cùng phiên bản với mã nguồn](../README.md#5-build-bridge-e2ee-từ-source).

```powershell
python -m pip install -e .
$env:FB_COOKIES = "c_user=...; xs=...; fr=...; datr=...;"
$env:FB_THREAD_ID = "ID_NHÓM_TEST"
python examples/01_echo_bot.py
```

Thay các giá trị mẫu bằng cookie và ID thật trên máy của bạn. Không commit cookie,
chụp màn hình terminal có cookie hoặc gửi chúng vào issue. Trên macOS/Linux,
dùng `export FB_COOKIES='...'` và `export FB_THREAD_ID='...'`.

## 01: Echo cơ bản

[`01_echo_bot.py`](01_echo_bot.py) trả lại text vào đúng nhóm `FB_THREAD_ID`.
Bot bỏ qua tin của chính tài khoản, tin ngoài nhóm, tin không có text và text
dài hơn 2000 ký tự. Mẫu này dùng Python MQTT thường, không cần Go.

File echo có dưới 20 dòng. Phần tạo session, lọc nhóm và đóng listener nằm trong
[`_common.py`](_common.py), dùng chung với mẫu 02. Đây là helper của các ví dụ,
không phải API public để import từ package `fbchat_v2`.

## 02: Biệt danh, danh sách thành viên và poll bằng tin nhắn

```powershell
$env:FB_ADMIN_ID = "ID_NGƯỜI_ĐƯỢC_PHÉP_ĐIỀU_KHIỂN"
python examples/02_group_manager.py
```

Mẫu [`02_group_manager.py`](02_group_manager.py) tiếp tục dùng cookie và nhóm ở
bước trên. Gửi lệnh từ tài khoản có ID khớp `FB_ADMIN_ID`, khác tài khoản bot:

- `/nick 100012345678 Biệt danh mới`: đổi biệt danh của thành viên đó.
- `/members an` tìm tên chứa "an", không phân biệt hoa thường. Bot trả tối đa
  20 kết quả sau khi lọc. Khi dùng `/members` không kèm từ khóa, thành viên
  thiếu tên hiển thị như `Chưa có tên: 007`. Bot chỉ tìm theo tên thật, không
  tìm theo ID hay nhãn thay thế. Lệnh chỉ xem danh sách, không kick.
- `/poll Đi ngày nào? | Thứ bảy | Chủ nhật`: mở poll có 2 đến 6 lựa chọn.
- `/close`: đóng poll và trả kết quả cuối.

Mọi thành viên trong nhóm đã chọn có thể gửi `1`, `2`, ... để bỏ phiếu hoặc đổi
phiếu, dùng `/results` để xem tổng. Poll giới hạn 1000 người, chỉ có một poll mở;
khởi động lại bot sẽ mất toàn bộ phiếu. Đây là poll bằng text, không tạo đối
tượng poll native của Messenger. Mẫu không lưu danh sách người bỏ phiếu ra file.

`FB_ADMIN_ID` là quyền điều khiển bot do bạn cấu hình. Facebook vẫn kiểm tra
quyền của tài khoản bot khi đổi biệt danh. API danh sách nhóm chỉ tải tối đa
50 cuộc trò chuyện; nếu nhóm không nằm trong kết quả, bot báo không tìm thấy,
không đoán danh sách thành viên.

## 03: E2EE với Go bridge

```powershell
$env:FB_CHAT_JID = "JID_HỘI_THOẠI_E2EE_TEST"
python examples/03_e2ee_bot.py
```

Mẫu [`03_e2ee_bot.py`](03_e2ee_bot.py) dùng `FB_COOKIES` cùng `FB_CHAT_JID`;
không dùng `FB_THREAD_ID`. Lấy đúng `chatJid` từ event của hội thoại, không tự
đoán bằng cách nối thread ID với một suffix. Nếu cần xem event schema và build
binary, đọc [hướng dẫn E2EE](../docs/messaging/e2ee.md).

Cần bridge Go cùng phiên bản Python package. Có thể đặt `FBCHAT_E2EE_BIN` trỏ
tới binary đã build; nếu dùng cơ chế tải tự động, thư viện kiểm checksum asset.
Chờ thông báo `E2EE READY`, sau đó gửi `/ping` hoặc `/echo Xin chào` từ tài khoản
khác vào hội thoại đã chọn. Event regular không được dùng để phản hồi trong mẫu này.

Callback chuyển event về queue asyncio, có giới hạn và báo số event bị bỏ khi
đầy. Mẫu chờ readiness, giới hạn retry của wrapper ở năm lượt và không tự gửi
lại khi kết quả gửi là `unknown`. Lượt chờ native reconnect không phải số lần
TCP connect của Go; xem [ReconnectPolicy](../docs/messaging/e2ee.md#tự-nối-lại).
Device mặc định chỉ nằm trong RAM; process bridge mất thì mẫu không tự pair lại.

## 04: Webhook ký HMAC và Redis phân tán

Mẫu 04 cần `webhook` cho HTTP và `encrypted-storage` cho phiên CLI. Chạy
`fbchat login` từ thư mục gốc để tạo phiên `.state/session.enc` nếu chưa có.
Nếu dùng Redis, thay lệnh cài bên dưới bằng
`python -m pip install -e ".[webhook,encrypted-storage,redis-storage]"`
rồi đặt `FB_REDIS_URL`. Để trống biến này khi không dùng Redis.

Thay URL mẫu bằng endpoint HTTPS của dịch vụ được phép nhận nội dung tin nhắn.
Khóa HMAC phải dài ít nhất 32 byte. Lệnh dưới sinh khóa mới từ 32 byte ngẫu
nhiên. Lưu và dùng chung chuỗi 64 ký tự này ở bot, các worker và bên nhận.
Khi khởi động lại, nạp lại khóa từ kho bí mật và bỏ qua lệnh sinh khóa.

```powershell
python -m pip install -e ".[webhook,encrypted-storage]"
fbchat login
$env:FB_WEBHOOK_URL = "https://webhook.example.com/receive"
$env:FB_WEBHOOK_SECRET = python -c "import secrets; print(secrets.token_hex(32))"
# Tùy chọn: bật Redis để chia sẻ reply token và relay đa worker
# $env:FB_REDIS_URL = "redis://127.0.0.1:6379/0"
python examples/04_webhook_bot.py
```

Mẫu [`04_webhook_bot.py`](04_webhook_bot.py) mở `/healthz`, `/livez`, `/metrics` và
`/reply` trên `127.0.0.1:8765`, chuyển tiếp tin văn bản kèm retry có `Retry-After`
và tự nối Redis nếu đặt `FB_REDIS_URL`.

## 05: Bot framework với `MessengerBot` và `BotRouter`

Mẫu 05 cần `encrypted-storage`. Nếu đã đăng nhập ở mẫu 04 và phiên còn hiệu
lực, dùng lại phiên đó và bỏ qua lệnh `fbchat login`. Chạy từ cùng thư mục
để CLI và bot cùng đọc `.state/session.enc`.

```powershell
python -m pip install -e ".[encrypted-storage]"
fbchat login
python examples/05_framework_bot.py
```

Mẫu [`05_framework_bot.py`](05_framework_bot.py) minh họa `BotRouter`,
middleware gắn quyền `FB_ADMIN_IDS`, lệnh `/ping` (alias `/p`),
`/echo`, `/status`, cùng handler cho ảnh đính kèm và reaction.

## Dừng và phạm vi sử dụng

Nhấn Ctrl+C để hủy task và chờ thư viện đóng listener/bridge. Chỉ chạy một bot
trên cùng tài khoản test tại một thời điểm. Hai mẫu đầu dành cho chat thường;
nếu không nhận được tin trong hội thoại mã hóa, chuyển sang mẫu 03.

Các mẫu minh họa API, chưa có lưu trạng thái bền vững hay chống spam đủ cho
nhóm lớn. Chúng không log nội dung chat, cookie hoặc lỗi provider thô. Thiếu
biến môi trường sẽ có thông báo cấu hình; lỗi provider chỉ in tên loại lỗi.
Các test trong repo chạy bằng mock/loopback, không thay cho kiểm chứng Facebook live.
