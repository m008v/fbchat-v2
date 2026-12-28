# Đăng nhập và lưu phiên

Bot tạo bằng `fbchat init` đọc tệp phiên mã hóa. Ví dụ 01 đến 03 đọc `FB_COOKIES`. Hãy chọn đúng cách cấp phiên cho chương trình đang chạy. Hai nguồn này độc lập.

## Đăng nhập bằng CLI {#session-login}

Cài [encrypted-storage](#install-extras) rồi chạy hai lệnh sau trong thư mục của bot.

```bash
fbchat login
fbchat doctor
```

Email, số điện thoại hoặc ID được nhập ở terminal. CLI ẩn mật khẩu và chỉ hỏi OTP khi cần. Nếu Facebook yêu cầu xác minh, hoàn tất trên giao diện chính thức. Khi chưa xác minh được phiên HTTP và các cookie cho bridge, CLI không lưu phiên mới.

Mặc định, CLI lưu vào `.state/session.enc`. Có thể đổi bằng `FB_SESSION_FILE`. Nếu không cấp `FB_SESSION_KEY`, lần đăng nhập đầu tiên tạo khóa riêng theo đường dẫn tuyệt đối của tệp phiên.

- **macOS và Linux** dùng `fbchat-v2/keys/` bên trong `XDG_CONFIG_HOME` hoặc `~/.config`.
- **Windows** dùng cùng thư mục con trong `LOCALAPPDATA` hoặc thư mục người dùng.
- **Dịch vụ** có thể lấy khóa Fernet cố định từ kho bí mật qua `FB_SESSION_KEY`. Cấp cùng khóa khi đăng nhập, kiểm tra và chạy bot.

> [!WARNING]
> Đổi thư mục làm việc có thể đổi cả đường dẫn phiên và khóa được tìm thấy. Giữ bản sao khóa riêng với bản sao phiên. Nếu mất khóa, [khôi phục quyền truy cập](#errors-key) trước khi ghi tệp khác.

## Từ cookie đến phiên HTTP {#session-from-cookies-to-datafb}

Cấp `FB_COOKIES` cho tiến trình dưới dạng giá trị của header `Cookie`, một dòng ASCII gồm các cặp `tên=giá_trị` cách nhau bằng dấu chấm phẩy. Bỏ tiền tố `Cookie:` và tránh dùng JSON. `AccountTransport` yêu cầu `c_user` dạng số và `xs` không rỗng. Bridge cần thêm `datr` và `fr`.

Đoạn sau dùng cookie của chính bạn do môi trường chạy cấp. `dataGetHome` đọc kho, gọi trang chủ và tách dữ liệu xác thực. Đặt đoạn có `await` trong hàm `async` như [ví dụ hoàn chỉnh](#async-model-cli-application-entry-point).

```python
from fbchat_v2 import EnvSessionStorage, dataGetHome

session = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
if session is None:
    raise RuntimeError("Session unavailable")
```

Nếu truyền cả `setCookies=` và `storage=`, chuỗi cookie được truyền trực tiếp sẽ được ưu tiên. Với kho mã hóa, phiên hợp lệ sẽ được lưu lại. Khi đọc từ kho đó, thư viện so sánh cookie cũ trước khi cập nhật để tránh ghi đè phiên vừa thay đổi.

## Dùng kết quả dataFB {#session-datafb-contract}

| Trường | Vai trò |
| --- | --- |
| `FacebookID` | ID tài khoản. Dùng để lọc tin của chính bot |
| `cookieFacebook` | Chuỗi cookie dùng lại cho kết nối đã xác thực |
| `fb_dtsg`, `fb_dtsg_ag`, `jazoest` | Dữ liệu xác thực cho yêu cầu tiếp theo |
| `hash`, `sessionID`, `clientRevision` | Ngữ cảnh phiên và phiên bản client |

Truyền nguyên đối tượng cho API cần `dataFB`. Dừng khi kết quả là `None`. Trong [AccountTransport](#httpx-account), xử lý `ValueError` nếu cookie sai định dạng hoặc sai tài khoản và `TransportError` khi có lỗi phiên hoặc lưu lượng. Kho bị khóa, hỏng hoặc có cập nhật đồng thời có thể báo `SessionStorageError`. Không in giá trị các trường này.

## Chọn kho phiên {#session-local-distributed-session-storage}

Các ví dụ dưới đây đọc **kho đã có dữ liệu**. Thay tên tài khoản khi chạy nhiều bot. Với kho mã hóa tự quản lý, có thể khởi tạo một lần bằng `await dataGetHome(setCookies=os.environ["FB_COOKIES"], storage=store)` rồi gỡ cookie khỏi môi trường chạy thường xuyên.

<!-- tab:storage-encrypted | Tệp mã hóa -->
Dành cho một tiến trình. Ví dụ dùng khóa do bạn cấp từ đầu. Nếu để CLI tự quản lý khóa, chạy bot do CLI tạo để dùng đúng cách tra khóa.

```python
import os
from fbchat_v2 import EncryptedFileSessionStorage, dataGetHome

store = EncryptedFileSessionStorage(
    os.getenv("FB_SESSION_FILE") or ".state/session.enc",
    key=os.environ["FB_SESSION_KEY"],
)
session = await dataGetHome(storage=store)
```
<!-- tab:storage-redis | Redis -->
Cài `redis-storage`, đặt tên riêng cho từng tài khoản và dùng kết nối riêng tư. `ttl_seconds` là thời gian sống của bản ghi sau mỗi lần lưu. Đóng client khi kết thúc.

```python
import os
from redis.asyncio import Redis
from fbchat_v2 import RedisSessionStorage, dataGetHome

client = Redis.from_url(os.environ["FB_REDIS_URL"])
try:
    store = RedisSessionStorage(
        client, name="support", key=os.environ["FB_SESSION_KEY"], ttl_seconds=86400
    )
    session = await dataGetHome(storage=store)
finally:
    await client.aclose()
```
<!-- tab:storage-file | Tệp JSON -->
Tệp JSON này chứa cookie dạng rõ ở trường `cookies`. Chỉ dùng để tương thích với cấu hình cũ, giới hạn quyền đọc và giữ ngoài Git.

```python
from fbchat_v2 import FileSessionStorage, dataGetHome

store = FileSessionStorage("config.json", key="cookies")
session = await dataGetHome(storage=store)
```
<!-- tab:storage-env | Biến môi trường -->
Phù hợp với dịch vụ cấp bí mật khi khởi động. `save()` và `clear()` chỉ sửa môi trường của tiến trình hiện tại.

```python
from fbchat_v2 import EnvSessionStorage, dataGetHome

store = EnvSessionStorage("FB_COOKIES")
session = await dataGetHome(storage=store)
```
<!-- /tabs -->

Với cả bốn cách, kiểm tra `session is None` trước khi gửi tin hoặc khởi chạy listener. [Cách xử lý khi phiên không hợp lệ](#errors-session).
