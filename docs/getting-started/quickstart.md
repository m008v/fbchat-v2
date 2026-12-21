# Cài đặt và chạy lần đầu

[Bắt đầu](quickstart.md) · [Tin nhắn thường](../messaging/standard.md) · [E2EE](../messaging/e2ee.md) · [Facebook](../features/facebook-actions.md) · [Tra nhanh](../recipes/cheatsheet.md)

Trong trang này:

- [Khởi động E2EE với fbchat](#khởi-động-e2ee-với-fbchat)
- [Chạy bot E2EE qua Docker Compose](#chạy-bot-e2ee-qua-docker-compose)
- [Cài package và kiểm tra session](#cài-package-và-kiểm-tra-session)
- [Làm việc với source](#làm-việc-với-source)
- [Tạo session và `dataFB`](#tạo-session-và-datafb)
- [Chọn bot mẫu](#chọn-bot-mẫu)
- [Bot mẫu `src/main.py`](#bot-mẫu-srcmainpy)
- [Session storage](#session-storage)
- [Chạy bot dài hạn](#chạy-bot-dài-hạn)

Dùng Python 3.10 trở lên. Các lệnh cài từ PyPI dùng `fbchat-v2` 2.4.1.
Để thử bản nguồn `2.4.2`, làm theo mục [Làm việc với source](#làm-việc-với-source) và build Go bridge từ cùng checkout.
Đây là API Facebook không chính thức; endpoint, token HTML, GraphQL `doc_id`,
payload MQTT và protocol E2EE có thể đổi mà không báo trước.

Cookie, mật khẩu, access token, TOTP secret và toàn bộ `dataFB` là thông tin
nhạy cảm. Không đưa chúng vào issue, log, dữ liệu test hoặc commit Git.

## Khởi động E2EE với fbchat

Cài CLI và Go bridge trước khi tạo bot.

```bash
python -m pip install "fbchat-v2[encrypted-storage]==2.4.1"
fbchat bridge install
fbchat init my-bot
cd my-bot
fbchat login
python bot.py
```

`fbchat bridge install` tự chọn asset theo hệ điều hành và kiến trúc. Lần tải
đầu đối chiếu `SHA256SUMS` của tag cùng phiên bản với checksum trong package
rồi kiểm tra binary trước khi đặt vào cache. Có sẵn Linux và macOS AMD64/ARM64,
cùng Windows AMD64. Nếu cài CLI từ checkout, build bridge từ cùng mã nguồn.
[Hướng dẫn build bridge](../../README.md#5-build-bridge-e2ee-từ-source)

`fbchat login` hỏi mật khẩu và chỉ hỏi mã OTP khi Facebook yêu cầu 2FA.
Phiên lưu ở `.state/session.enc`. Khi chưa cấp `FB_SESSION_KEY`, CLI tạo khóa
riêng và lưu với quyền chỉ người dùng trong thư mục cấu hình của họ. Có thể
dùng `FB_SESSION_FILE` để chọn file phiên. Khi đổi đường dẫn, cấp lại giá trị
khóa qua `FB_SESSION_KEY` hoặc đăng nhập lại ở đường dẫn mới.

Ngoài Python, SHA-256 của bridge và HTTPS, `fbchat doctor` kiểm tra riêng
phiên HTTP và cookie cần cho bot mẫu. Phiên có `c_user` và `xs` có thể dùng
HTTP nhưng bot mẫu cần thêm `datr` và `fr` khác rỗng. Thiếu cookie cần thiết
thì `doctor` trả mã thoát 1 và `fbchat login` giữ nguyên phiên đã lưu.
Các kiểm tra này chưa thực hiện bắt tay E2EE. Với binary tự build, cấp
SHA-256 tin cậy qua `FBCHAT_E2EE_SHA256` để Doctor xác minh.
Đặt `FB_CHAT_JID` bằng JID hội thoại của bạn để bot trả lời `/ping`.

## Chạy bot E2EE qua Docker Compose

Chạy các lệnh sau từ thư mục gốc của checkout.

```bash
git submodule update --init --recursive bridge-e2ee/meta
docker compose build
docker compose run --rm bot fbchat login
docker compose run --rm bot fbchat doctor
docker compose up -d
docker compose logs -f bot
```

Image đóng gói CLI, bot mẫu và Go bridge cùng phiên bản. Container chạy bằng
user riêng và dùng hai volume để giữ file phiên mã hóa và khóa sau khi tạo lại
container. Compose nhận `FB_CHAT_JID` và `FB_HTTP_PROXY` từ môi trường hoặc
file `.env` cục bộ. Đặt `FB_CHAT_JID` trước `docker compose up -d` để bật
trả lời `/ping` trong đúng hội thoại đó.

## Cài package và kiểm tra session

```bash
python -m pip install "fbchat-v2==2.4.1"
```

Đặt cookie vào biến môi trường `FB_COOKIES` trên máy của bạn. Trong PowerShell:

```powershell
$env:FB_COOKIES = "c_user=...; xs=...; fr=...; datr=...;"
```

Thay giá trị mẫu bằng cookie phiên của bạn. Không gửi cookie cho người khác.
Lưu đoạn sau thành `check_session.py` và chạy `python check_session.py` trong
chính terminal vừa đặt biến môi trường. Ví dụ chỉ tạo session, chưa gửi tin nhắn:

```python
import asyncio

from fbchat_v2 import EnvSessionStorage, dataGetHome


async def main() -> None:
    data_fb = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
    if data_fb is None:
        raise RuntimeError("Không tạo được session Facebook.")
    print("Đã tạo session Facebook.")


if __name__ == "__main__":
    asyncio.run(main())
```

Sau khi có session, xem [gửi và nhận tin thường](../messaging/standard.md).
HTTP API và Python MQTT thường không cần Go. Cuộc trò chuyện E2EE cần
[bridge Go cùng phiên bản](../messaging/e2ee.md); bot mẫu `src/main.py` cũng bắt buộc E2EE.

Xem [vận hành bot và kết nối webhook](operations.md) để quản lý nhiều tài khoản,
thu thập metrics và nhận reply qua REST.

Các ví dụ ngắn ở các trang còn lại dùng lại `data_fb` từ bước tạo session.
Đặt những lệnh có `await` trong coroutine của ứng dụng. Không chạy các ví dụ
xóa bài, block user hoặc đổi admin trên dữ liệu thật nếu chưa kiểm tra ID.

## Làm việc với source

```bash
git clone --recurse-submodules https://github.com/m008v/fbchat-v2.git
cd fbchat-v2
python -m venv .venv

# Windows PowerShell
.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate

python -m pip install -e ".[dev]"
python scripts/verify_distribution.py
```

Sau khi cài ở chế độ editable, các script trong virtual environment có thể import `fbchat_v2`.
Không cần đặt `PYTHONPATH=src` hoặc thêm prefix `src.` vào import.
Để cài CLI từ checkout chỉ với extra mã hóa, dùng `python -m pip install -e ".[encrypted-storage]"`.

Sửa thư viện trong `src/_core`, `src/_features` và `src/_messaging`. Khi cài hoặc
build, package `fbchat_v2` được sinh vào `build/fbchat_v2`; thư mục này không
đưa vào Git. Sau khi sửa source, chạy `python scripts/sync_canonical_package.py`
hoặc cài editable lại để cập nhật package trước khi thử bot.

```python
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._features._facebook import _search
from fbchat_v2._messaging._send import api as SendAPI
```

Ứng dụng không nên import các helper riêng như `_build_`, `_parse_` hoặc `_BridgeProcess`. Chúng phục vụ nội bộ và có thể thay đổi giữa các phiên bản.


## Tạo session và `dataFB`

API:

```python
async def dataGetHome(
    setCookies: str | None = None,
    storage: SessionStorage | RedisSessionStorage | None = None,
) -> dict[str, Any] | None:
    ...
```

### Từ chuỗi cookie

```python
from fbchat_v2._core._session import dataGetHome

data_fb = await dataGetHome("c_user=...; xs=...; fr=...; datr=...;")
if data_fb is None:
    raise RuntimeError("Không tạo được session Facebook.")
```

`dataGetHome()` tải trang chủ qua HTTPS, đọc token từ HTML và trả dict khi đủ các trường bắt buộc:

```python
{
    "fb_dtsg": "...",
    "fb_dtsg_ag": "...",       # Có thể không xuất hiện ở mọi response
    "jazoest": "...",
    "hash": "...",             # Có thể không xuất hiện ở mọi response
    "sessionID": "...",
    "FacebookID": "1000...",
    "clientRevision": "...",
    "cookieFacebook": "c_user=...; xs=...; ...",
}
```

Các trường bắt buộc là `fb_dtsg`, `jazoest`, `sessionID`, `FacebookID` và `clientRevision`. `FacebookID` phải là chuỗi số. Nếu thiếu cookie hoặc HTML thiếu token, hàm trả `None`. Với `AccountTransport`, các lỗi như checkpoint và rate limit được trả qua `TransportError`. Kho mã hóa báo `SessionStorageError` khi có lỗi đọc, ghi hoặc giải mã.

### Không log `dataFB`

Sai:

```python
print(data_fb)
logger.debug("session=%r", data_fb)
```

Đúng hơn:

```python
logger.info("Facebook session ready for uid=%s", data_fb["FacebookID"])
```


## Chọn bot mẫu

Bắt đầu với [echo cơ bản](../../examples/01_echo_bot.py), rồi thử
[quản lý nhóm](../../examples/02_group_manager.py) hoặc
[E2EE có Go bridge](../../examples/03_e2ee_bot.py).
[Hướng dẫn chạy](../../examples/README.md) ghi các biến môi trường và lệnh cho
từng mẫu. Mẫu echo có dưới 20 dòng; phần kết nối/cleanup dùng chung ở `_common.py`.

## Bot mẫu `src/main.py`

Chạy các lệnh sau từ thư mục gốc repo, sau khi đã cài editable ở mục
[Làm việc với source](#làm-việc-với-source):

```bash
python src/main.py
```

Lần đầu, bot tạo `src/config.json` nếu chưa có. Cấp cookie qua secret môi trường
`FB_COOKIES` hoặc mở [kho phiên mã hóa](#chạy-bot-dài-hạn) đã lưu.
Bot cần [bridge E2EE cùng phiên bản](../messaging/e2ee.md#tìm-binary-bridge).

Bot mẫu minh họa cách khởi động, nhận tin và dừng listener. Đây không phải framework bot để dùng nguyên trạng khi triển khai.

Bot mẫu cần Go E2EE bridge và chỉ xử lý lệnh sau khi E2EE sẵn sàng. Nó kiểm tra readiness theo từng khoảng `startup_timeout` và tiếp tục chờ khi listener đang `reconnecting`; lỗi terminal khiến bot dừng. Bot không chuyển sang Python MQTT. Nếu chỉ cần listener MQTT thường, hãy khởi tạo `listeningEvent` riêng; đó không phải chế độ dự phòng của bot mẫu.

### Cấu hình

```json
{
  "prefix": "/",
  "admins": ["100012345678"],
  "log_message_content": false,
  "debug_errors": false
}
```

Bot giữ file cấu hình ở chế độ `0600` trên POSIX hoặc ACL chỉ dành cho user
hiện tại và SYSTEM trên Windows.
Mặc định bot ẩn nội dung chat và chi tiết exception. Hai cờ `log_message_content`
và `debug_errors` dùng khi cần chẩn đoán.

### Luồng runtime

1. `load_config()` siết quyền file và validate `prefix`, `admins` cùng hai cờ log.
2. `AccountTransport` mở client. `dataGetHome()` lấy cookie từ biến môi trường
   hoặc kho đã chọn, rồi nạp token phiên bằng client đó.
3. Bot chờ E2EE sẵn sàng. Callback bridge đưa event vào queue qua `call_soon_threadsafe`.
4. Bot bỏ tin của chính mình, lọc trùng theo message ID và trả lời qua bridge.
5. Khi dừng, bot đóng bridge, chờ listener kết thúc rồi đóng HTTP client.

### Command có sẵn

| Lệnh | Mục đích |
|---|---|
| `/ping` | Đo latency dựa trên timestamp event |
| `/help` | Liệt kê lệnh |
| `/id` | In type, chatJid, threadID, userID, senderJid, messageID |
| `/echo <text>` | Reply lại text |
| `/search <query>` | Gọi `_search.func` bằng HTTP client dùng chung |
| `/unsend` | Admin thu hồi tin E2EE cuối của bot trong chat |

Để thêm lệnh, viết async handler rồi đăng ký trong `self._handlers`. Không chạy tác vụ tính toán nặng ngay trong handler; hãy đưa chúng sang process pool hoặc worker phù hợp.


## Session storage

| Class | Mục đích |
|---|---|
| `SessionStorage` | Interface `load`, `save`, `clear` |
| `FileSessionStorage` | Lưu cookie trong một key của file JSON |
| `EnvSessionStorage` | Đọc và ghi biến môi trường của tiến trình |
| `EncryptedFileSessionStorage` | Lưu cookie và token phiên trong file Fernet, dành cho một tiến trình |
| `RedisSessionStorage` | Lưu bản ghi Fernet dùng chung giữa các tiến trình, dùng Redis async |

### File JSON local

```python
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._core._storage import FileSessionStorage

storage = FileSessionStorage("src/config.json", key="cookies")
data_fb = await dataGetHome(storage=storage)
```

Từ bản nguồn `2.4.2`, `FileSessionStorage` đọc được JSON UTF-8 có hoặc không có BOM.
`load()` trả `None` nếu không lấy được cookie. Khi file đã tồn tại nhưng không
đọc được hoặc nội dung không phải một đối tượng JSON, `save()` và `clear()`
báo `SessionStorageError` và giữ nguyên file. Lỗi I/O khi ghi hoặc thay file cũng
được báo qua `SessionStorageError`. Nếu không dọn được file tạm, kiểm tra quyền
truy cập và bảo vệ cả file tạm vì nó có thể chứa cookie.

`save()` giữ các khóa khác, ghi file tạm, flush, `fsync` rồi thay file bằng
`os.replace()`. Cookie lưu ở dạng văn bản thuần nên ứng dụng cần bảo vệ quyền truy cập file.

### Biến môi trường

```python
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._core._storage import EnvSessionStorage

data_fb = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
```

Windows PowerShell:

```powershell
$env:FB_COOKIES = "c_user=...; xs=...; fr=...; datr=...;"
```

Biến môi trường giúp giữ thông tin nhạy cảm ngoài mã nguồn, nhưng tiến trình cùng quyền vẫn có thể đọc chúng. Khi triển khai, nên dùng công cụ quản lý secret của nền tảng đang chạy.

## Chạy bot dài hạn

Các API dưới đây có trong source hiện tại. Cài thêm `encrypted-storage` để
dùng kho file, hoặc `redis-storage` để dùng Redis.

```bash
python -m pip install -e '.[encrypted-storage]'
```

Tạo một khóa bằng `cryptography.fernet.Fernet.generate_key()` và lưu khóa vào
secret `FB_SESSION_KEY`. Giữ cùng khóa khi khởi động lại. Chọn file riêng cho
từng tài khoản. Từ lần sau, bỏ `FB_COOKIES` để đọc cookie trong kho đã lưu.

```python
import os

from fbchat_v2 import AccountTransport, EncryptedFileSessionStorage, dataGetHome

store = EncryptedFileSessionStorage(".state/session.enc", key=os.environ["FB_SESSION_KEY"])
async with AccountTransport(proxy=os.environ.get("FB_HTTP_PROXY") or None):
    data_fb = await dataGetHome(os.environ.get("FB_COOKIES") or None, storage=store)
    if data_fb is None:
        raise RuntimeError("Cần cấu hình cookie cho tài khoản.")
    # Khởi động bot và chờ listener dừng trong cùng khối async with.
```

`src/main.py` đọc sẵn `FB_SESSION_KEY` và `FB_HTTP_PROXY`. Dùng
`FB_SESSION_FILE` cùng khóa mã hóa để đổi đường dẫn mặc định `.state/session.enc`.
Nếu trước đây dùng trường `cookies` trong JSON, cấp lại cookie qua secret
`FB_COOKIES` cùng khóa, rồi kiểm tra bot mở được kho sau khi khởi động lại bằng
khóa. Sau khi xác nhận, xóa trường `cookies` trong cấu hình cũ. Nếu đổi khóa,
chọn file mới rồi cấp lại cookie hợp lệ.

Chạy một `AccountTransport` cho mỗi tài khoản, trong một event loop. Các API
HTTP Facebook trong khối dùng chung pool và dùng HTTP/2 nếu máy chủ hỗ trợ.
`proxy` nhận URL HTTP/HTTPS hoặc `socks5://host:port`. Với SOCKS5, cài thêm extra
`socks`. Proxy này áp dụng cho HTTP Python. Kết nối riêng của Paho MQTT và Go
bridge dùng cấu hình của chúng. Trong khối `AccountTransport`, bỏ tham số `client=`
ở các lệnh dùng `data_fb`.

Khi response báo rõ `fb_dtsg` hoặc CSRF token hết hạn, transport tải lại token
bằng cookie hiện tại và cập nhật `data_fb`. Các request cùng lúc dùng chung lần
làm mới. Truy vấn đọc danh sách thread có thể chạy lại một lần. Với lệnh gửi
và thao tác ghi, caller nhận `session_token_expired`. Cờ `session_refreshed=True`
báo token mới chưa bị từ chối. Nếu lần đọc lại cũng bị báo hết hạn,
`session_refreshed=False` và `retry_after` cho biết số giây còn phải chờ.
Trong khoảng này, lệnh ghi đang chờ cũng bị chặn trước khi gửi.
Không tự gửi lại lệnh ghi chỉ dựa trên trạng thái làm mới token.

`SendRateLimit` mặc định cho mỗi hội thoại 1 lượt gửi/giây với burst 3. Cả tài
khoản có 5 lượt/giây với burst 10. Khi hết lượt, đọc `TransportError.retry_after`
để biết lúc gửi lệnh mới. Sau `429` hoặc `503` có `Retry-After`, transport từ
chối request HTTP và lệnh gửi qua bridge trong thời gian chờ. Nếu nhận
`auth_required` qua redirect, phản hồi lỗi hoặc form xác thực, xác thực
tài khoản rồi mở scope mới với cookie hợp lệ. Với `_send_e2ee.api`, đọc `payload.error-code` và
`payload.retry_after` trong dict kết quả.

### Dùng Redis giữa các tiến trình

Cài `python -m pip install -e '.[redis-storage]'`. Cấp `FB_REDIS_URL` và
`FB_SESSION_KEY` từ secret của môi trường chạy. Với Redis qua mạng, dùng TLS và
ACL giới hạn ở các lệnh cần cho key của ứng dụng.

```python
import os

from fbchat_v2 import AccountTransport, RedisSessionStorage, dataGetHome
from redis.asyncio import Redis

async with Redis.from_url(
    os.environ["FB_REDIS_URL"], socket_timeout=5, socket_connect_timeout=5
) as redis:
    store = RedisSessionStorage(redis, name="bot-a", key=os.environ["FB_SESSION_KEY"])
    async with AccountTransport():
        data_fb = await dataGetHome(storage=store)
        if data_fb is None:
            raise RuntimeError("Cần khởi tạo cookie cho bot-a.")
        # Khởi động bot ở đây.
```

Để khởi tạo hoặc đổi cookie, gọi `await store.save(cookie)` từ tiến trình quản
trị, dùng cùng `name` và khóa trên các replica của tài khoản đó. Redis kiểm tra
bản ghi trước khi lưu token mới, nên tiến trình cũ sẽ báo lỗi nếu cookie đã được
thay hoặc xóa. `ttl_seconds` là tùy chọn. Nếu bật TTL, nhớ cấp lại phiên khi bản
ghi hết hạn. Khóa làm mới token và quota gửi chạy trong từng tiến trình. Dùng
một listener cho mỗi device E2EE và điều phối quota chung ở ứng dụng nếu nhiều
replica cùng gửi cho một tài khoản.

Xem [cách dùng asyncio](../recipes/cheatsheet.md#mô-hình-thực-thi-async),
[HTTP client dùng chung](../recipes/cheatsheet.md#http-transport-và-connection-pool)
và [đăng nhập bằng mật khẩu/2FA](../recipes/cheatsheet.md#login-credential-và-2fa)
khi cần tích hợp sâu hơn.
