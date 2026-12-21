# fbchat-v2 v2.4.2

## Gửi tin và tải tệp

- Khi nhiều lệnh dùng chung `E2EESendAPI`, mỗi lệnh giữ riêng người nhận,
  nội dung, tin được trả lời và kết quả. Dùng giá trị trả về của từng lệnh
  để xử lý thành công hoặc lỗi. `sender.results` là trường debug dùng chung.
- Go bridge tải tệp thường qua proxy HTTP, HTTPS hoặc SOCKS5 của tài khoản
  đã cấu hình. Tài khoản không cấu hình proxy vẫn dùng thiết lập mặc định.
- Với tin thường, bridge chỉ báo `acknowledged` khi ACK khớp OTID và có ID
  từ máy chủ. Máy chủ từ chối thì lệnh báo lỗi. Thiếu ACK thì trả `unknown`.
- Khi gửi văn bản E2EE, bridge dành thời gian trả kết quả trước hạn RPC.
  Nếu kết quả là `unknown`, không tự gửi lại dù đã có `messageId`.

## Phiên và dữ liệu người dùng

- `dataGetHome` và upload trực tiếp bỏ dấu cách và tab ở hai đầu cookie.
  Định dạng `setCookies` khi đăng nhập giữ nguyên. Khi lấy trang chủ thất
  bại, log chỉ ghi mã HTTP hoặc loại lỗi. Kho phiên kiểm tra cookie gốc
  trước khi ghi để tránh ghi đè phiên vừa được cập nhật.
- `createNote` và `deleteNote` chặn chuỗi trắng và giá trị sai kiểu trước khi gửi.
  `recreateNote` kiểm tra ID và nội dung mới trước khi xóa. Nếu đã xác nhận
  xóa và bước tạo báo lỗi, kết quả lỗi hoặc ngoại lệ `TransportError` có
  `deleted=True`. Server không tự khôi phục note cũ.
- `FileSessionStorage` đọc được file JSON UTF-8 có BOM. Nếu file hiện có
  không đọc được hoặc không chứa một đối tượng JSON hợp lệ, `save()` và
  `clear()` báo `SessionStorageError` và giữ nguyên file. Lỗi hệ thống khi
  ghi, thay file hoặc dọn file tạm cũng được báo qua `SessionStorageError`.

## Bot và webhook

- Listener chạy trên luồng riêng, để các bot vẫn gửi và dừng được khi pool
  mặc định có ít worker. Kênh thường có thể kết nối lại độc lập với E2EE.
- Bản chính thức có thể thay tin tạm cùng ID một lần. Lệnh đã xử lý trên
  bản tạm không chạy lại chỉ vì khác chữ hoa hoặc khoảng trắng quanh lệnh.
- Khi webhook từng có lần giao chưa rõ kết quả, lỗi kết nối tiếp theo
  không thu hồi token và khóa chống trùng. Worker Redis giữ chỗ token ngay
  trước khi gửi, hoàn lại khi chắc chắn chưa gửi và giữ nguyên hạn.
- Các tài khoản có hàng đợi riêng, chạy song song trong giới hạn cấu hình.
  Heartbeat tiếp tục khi bot khác đang chờ trả lời.
- Nếu worker chết khi mới giữ chỗ, token còn hạn dùng lại được sau khi
  ingress nhả chỗ hoặc khóa hết hạn. Sau khi Redis đánh dấu bắt đầu gửi,
  worker chết có thể làm mất phản hồi. Không tự gửi lại khi chưa rõ kết quả.
- Ingress gỡ ID khỏi hàng đợi khi ngừng chờ. `max_pending` giới hạn số ID
  đang chờ trên mỗi tài khoản Redis, mặc định 1.024. Hàng đợi đầy trả
  HTTP 503 `storage_unavailable` và giữ nguyên các lệnh còn hạn.
- Nếu `when` ném ngoại lệ, bot báo qua `on_error` và xét tiếp các route khác.
- Khi mất lease, bot chặn các lệnh thay đổi trạng thái còn chờ ghi sang bridge.
  Lệnh đã bắt đầu ghi vẫn có thể đến máy chủ.
- Với `messageEdit` E2EE, `data.threadId` là JID cuộc trò chuyện. Bridge gửi
  thêm `isE2EE`, `senderId` và `senderJid`. Nếu đọc JSON trực tiếp, hãy nhận
  cả JID dạng chuỗi và ID dạng số của tin thường.

## Kết nối và nhận tin

- Khi dừng listener MQTT, các lệnh `get_message_blocking(block=True)` đang
  chờ trả `None`. Tin của phiên mới được giữ cho lần đọc tiếp theo.
  Nếu bên nhận vừa lấy tin và hàng đợi đã có chỗ, MQTT giữ các tin còn lại.
- Hủy `get_message()` không làm mất tin sau đó. Listener đánh thức bên đang
  chờ nhận tin khi dừng hẳn. Nếu hàng đợi MQTT tràn, listener lấy lại sequence
  một lần và giữ lỗi xác thực nếu có. Khi đã có token và sequence, listener
  đồng bộ tiếp mà không dùng lỗi tra cứu của lượt trước.
- Dùng `get_message(timeout=None)` để chờ không giới hạn. Timeout âm,
  `NaN` hoặc vô cực gây `ValueError` ngay, kể cả khi hàng đợi đã có tin.
- MQTT từ chối xác thực khi sửa tin hoặc đổi chủ đề sẽ chặn cả HTTP và MQTT
  dùng chung `AccountTransport` cho đến khi phiên được cập nhật.
- Watchdog chỉ thử lại lỗi mạng cho phép phục hồi. Khi bridge báo lỗi vĩnh
  viễn, cấm thử lại hoặc trả mã chưa biết, hãy xem `connection_status`.
  Nếu pipe ngừng nhận dữ liệu, watchdog có thể khởi động lại bridge theo
  chính sách kết nối lại. Thư viện không tự gửi lại tin đang ghi dở.
- Khi bridge gặp lỗi buộc dừng, `connection_status` báo `auth_required`
  hoặc `fatal` ngay cả khi callback còn bận. Tin đến sau lỗi không làm mất
  tín hiệu dừng hay khiến listener báo đã kết nối trở lại.
- Khi hàng đợi bridge tràn, listener vẫn nhận được trạng thái phục hồi.
  Nếu bên đọc đã tạo chỗ trống, bridge không bỏ thêm sự kiện.

## Sender E2EE và binary

- Image Docker cho phép người dùng `fbchat` đọc `bridge.sha256` khi khởi động
  mà không cần quyền root. Docker bỏ qua cache `.tmp` của bridge khi build.
- `async with E2EESendAPI(dataFB=...)` kiểm tra phiên bản, tính năng và
  trạng thái các kênh trước khi trả sender. Hủy khởi tạo sẽ thu dọn bridge
  của chính lần kết nối đó. Muốn bật E2EE sau `aconnect(enable_e2ee=False)`,
  hãy đóng sender rồi kết nối lại.
- Khi dùng `FBCHAT_E2EE_SHA256`, hãy cập nhật SHA-256 cùng binary rồi khởi
  động lại bot. Bridge xác minh lại trước mỗi lần chạy, kể cả lúc phục hồi.
  Thiếu checksum hoặc gặp lỗi đọc thì dừng và giữ cache. Khi checksum sai,
  cache chỉ được thay sau khi xác minh bản tải mới.

## Thay đổi cần lưu ý khi nâng cấp

- Webhook cấp token sau khi có lượt gửi. Nếu bị hủy trước POST, worker khác
  có thể nhận lại sự kiện. Token hết hạn hoặc đã dùng sẽ chặn lần thử tiếp.
- `loginFacebook` kiểm tra lỗi API, `c_user` và `xs` ngay cả khi HTTP trả
  200 và cả sau 2FA. Lỗi trả mô tả cục bộ cùng mã số, `fbtrace_id=None`.
  CLI chỉ lưu phiên bot khi có thêm `datr` và `fr`. Dùng `fbchat doctor`
  để xem riêng kết quả HTTP và điều kiện cookie của bot.
- Nếu batch đọc vẫn báo lỗi token sau khi làm mới, xem `retry_after` và
  `session_refreshed=False`. Thư viện giữ timeout của HTTPX client truyền vào
  trừ khi request có timeout riêng. Batch đọc danh sách thread thử tối đa
  ba lần khi gặp lỗi mạng hoặc timeout.
- Khi xóa hoặc lưu trữ bài dạng `my_post`, ID chủ bài lấy từ phiên.
  Thao tác GraphQL cần đúng dữ liệu xác nhận. Lệnh quản trị nhóm và thu
  hồi tin HTTP kiểm lỗi trong cả `payload`. MQTT bỏ qua bản ghi thread lỗi
  nếu batch thành công và còn sequence hợp lệ.
- `_all_thread_data.features()` xử lý riêng từng danh sách bị thiếu hoặc
  `null`. Số đếm `0` có thể do Facebook chưa trả danh sách đó.
  Tên sai kiểu trả về `None` trong Python hoặc `null` trong JSON. Khi xuất
  thành viên, `avatarUrl` chỉ giữ URL HTTP hoặc HTTPS tuyệt đối có host và
  không kèm thông tin đăng nhập. URL sai cú pháp trở thành `null`.
- Mẫu `/members` hiển thị `Chưa có tên: 007` nếu thành viên `007` thiếu tên.
  Tìm kiếm chỉ xét tên thật và trả tối đa 20 kết quả.
- `_createPost` vẫn yêu cầu đăng **công khai** (`base_state=EVERYONE`).
  Ví dụ tìm kiếm, thông tin người dùng và Marketplace dùng đúng tham số.
  [Mẫu 04 và 05](../examples/README.md) ghi rõ các extra cần cài và cách
  tạo phiên. Mẫu webhook hướng dẫn sinh khóa ngẫu nhiên.

**Khi nâng cấp Redis relay**, cập nhật cả ingress và worker lên `2.4.2`
cùng đợt vì các khóa tạm `ready` và `outbox` đã đổi phiên bản.

Khi dùng `FBCHAT_E2EE_BIN` hoặc `binary_path`, chọn Go bridge `2.4.2`
cùng phiên bản với gói Python.
