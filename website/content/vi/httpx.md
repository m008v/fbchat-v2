# Kết nối HTTPX, proxy và giới hạn gửi

Với vài truy vấn trên một [phiên có sẵn](#session), bạn có thể truyền `httpx.AsyncClient` vào các hàm hỗ trợ `client=`. Với tác vụ chạy lâu, `AccountTransport` quản lý kết nối, token và hạn mức gửi theo tài khoản. [`MessengerBot`](#bot) đã mở transport riêng trong `run()`.

## Dùng lại HTTP client và đặt timeout {#httpx-client}

Ví dụ đọc số thông báo trong danh sách trả về, dùng `data_fb` đã lấy từ `dataGetHome`. Nếu có thêm truy vấn, dùng chung `client` trong cùng khối `async with` để tái sử dụng kết nối cho tài khoản này.

```python
import asyncio

import httpx

from fbchat_v2._features._facebook import _notification


async def count_notifications(data_fb) -> int:
    timeout = httpx.Timeout(15.0, connect=5.0, pool=2.0)
    limits = httpx.Limits(max_connections=8, max_keepalive_connections=4)
    async with httpx.AsyncClient(
        timeout=timeout, limits=limits, trust_env=False
    ) as client:
        result = await asyncio.wait_for(
            _notification.func(data_fb, client=client), timeout=20.0
        )
        if result.get("success") != 1:
            raise RuntimeError("Could not read notifications")
        return len(result["NotificationResults"])
```

[Timeout của HTTPX](https://www.python-httpx.org/advanced/timeouts/) áp dụng riêng cho từng giai đoạn. Ví dụ cho phép chờ kết nối trong pool 2 giây, mở kết nối 5 giây, chờ đọc hoặc ghi từng phần dữ liệu 15 giây. `asyncio.wait_for` đặt hạn 20 giây cho cả lời gọi và yêu cầu hủy khi hết hạn.

- Với `client=`, yêu cầu không chỉ định timeout sẽ kế thừa cấu hình của client. `timeout=None` được truyền tường minh sẽ tắt giới hạn thời gian của HTTPX cho yêu cầu đó.
- Nếu thư viện tự tạo client, lớp HTTP dùng mặc định 60 giây khi yêu cầu không chỉ định timeout. Bước tải trang để mở phiên đặt riêng 30 giây.
- `dataGetHome` nhận cookie hoặc `storage=`. Để quản lý kết nối ngay từ lúc mở phiên, dùng `AccountTransport` ở phần sau.

## Giữ một transport cho mỗi tài khoản {#httpx-account}

Đặt `FB_COOKIES` qua [nguồn cấu hình riêng](#security) của tiến trình. Hàm sau mở phiên, đọc thông báo và tự đóng pool khi thoát khối. Trong ứng dụng chạy lâu, giữ các thao tác của cùng tài khoản trong khối này đến khi tác vụ cuối cùng đã dừng.

```python
import os

from fbchat_v2 import AccountTransport, EnvSessionStorage, SendRateLimit, dataGetHome
from fbchat_v2._features._facebook import _notification


async def read_account() -> list[str]:
    async with AccountTransport(
        proxy=os.getenv("FB_HTTP_PROXY") or None,
        rate_limit=SendRateLimit(),
    ):
        data_fb = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
        if data_fb is None:
            raise RuntimeError("Check the session")
        result = await _notification.func(data_fb)
        if result.get("success") != 1:
            raise RuntimeError("Could not read notifications")
        return result["NotificationResults"]
```

Tạo transport mới cho mỗi vòng đời phiên và giữ nguyên event loop. Transport dùng HTTP/2 nếu máy chủ hỗ trợ, mặc định tối đa 16 kết nối và giữ lại tối đa 8 kết nối rảnh. Với các API Facebook trong khối, bỏ `client=` và dùng đúng `data_fb` đã nhận ở đây. Truyền thêm client, cookie khác hay proxy khác có thể khiến yêu cầu bị từ chối trước khi gửi.

## Chọn proxy cho HTTP, MQTT và bridge {#httpx-proxy}

Cài extra `socks` khi dùng SOCKS5.

```bash
python -m pip install "fbchat-v2[socks]=={{version}}"
```

Dùng URL có host và cổng, chẳng hạn `socks5://127.0.0.1:1080` khi có proxy chạy ở máy cục bộ. Bỏ đường dẫn, query và fragment. Giữ URL có thông tin đăng nhập trong kho bí mật, tránh in URL khi báo lỗi.

| Kết nối | Cấu hình |
| --- | --- |
| `AccountTransport` và Go bridge | Hỗ trợ `http://`, `https://` và `socks5://`. Ví dụ trên truyền `FB_HTTP_PROXY` vào `proxy=`. Transport đặt `trust_env=False`. |
| [`listeningEvent` qua Paho MQTT](#mqtt) | Chấp nhận `http://` và `socks5://`. Proxy `https://` bị từ chối khi cấu hình. |
| [`listeningE2EEEvent`](#e2ee-listener) và `listeningEvent` trong transport | Listener lấy proxy của tài khoản. Nếu truyền thêm `proxy=`, giá trị phải trùng với proxy đang dùng. |
| `httpx.AsyncClient` do ứng dụng tạo | Đặt `proxy=` khi khởi tạo client. Ứng dụng chịu trách nhiệm đóng client. |

Trong v{{version}}, lớp HTTP do thư viện quản lý đóng luồng SOCKS5 khi bắt tay proxy hoặc TLS thất bại trước lúc pool nhận kết nối. Nếu tự mở client, vẫn cần `async with` hoặc `await client.aclose()` kể cả khi hủy tác vụ.

## Phân biệt hạn mức cục bộ và giới hạn từ máy chủ {#httpx-limits}

`SendRateLimit()` dùng hạn mức trong bộ nhớ của transport. Các đường gửi HTTP, MQTT và bridge đi qua transport cùng chia sẻ hạn mức. Bảng sau mô tả cấu hình mặc định của thư viện. Facebook có thể đặt giới hạn riêng.

| Phạm vi | Tốc độ bổ sung | Số lượt tích lũy tối đa |
| --- | --- | --- |
| Mỗi cuộc trò chuyện | 1 lượt/giây | 3 |
| Cả tài khoản | 5 lượt/giây | 10 |

Khi đã tích lũy đủ, tài khoản có thể gửi liên tiếp ba tin vào một cuộc trò chuyện. Tin thứ tư phải chờ một lượt mới dù tài khoản vẫn còn lượt ở nơi khác. Lệnh có nhiều đích tiêu một lượt tài khoản cho mỗi đích khác nhau. Với cấu hình mặc định, lệnh có hơn 10 đích khác nhau vượt `account_burst` và gây `ValueError` dù chờ bao lâu. `max_threads` giới hạn số hội thoại được theo dõi, mặc định là 1.024. [Redis điều phối worker](#deploy-workers) nhưng hạn mức vẫn nằm tại tiến trình đang giữ tài khoản.

Khi máy chủ trả 429 hoặc 503 kèm `Retry-After`, transport áp dụng thời gian chờ cho tài khoản. Với 429 thiếu thời gian chờ hợp lệ, mặc định là 60 giây. Sau thời gian này, tài khoản có một lượt gửi để bắt đầu lại.

## Xử lý lỗi trước khi thử lại {#httpx-errors}

Đọc `exc.reason` khi bắt `TransportError`. Các hàm như `_notification.func` cũng có thể trả từ điển lỗi nên hãy kiểm tra `success` như trong hai ví dụ trên. Với `_send_e2ee.api`, xem `payload["error-code"]` và `payload.get("retry_after")` trong kết quả lỗi.

| `reason` | Bước tiếp theo |
| --- | --- |
| `local_rate_limited` | Tạm dừng hàng đợi gửi theo `retry_after`. Giới hạn tổng số lần thử. |
| `rate_limited` | Tạm dừng yêu cầu của cả tài khoản theo `retry_after`, tính bằng giây. |
| `auth_required` | Xử lý yêu cầu xác thực của Facebook rồi mở transport mới với [phiên hợp lệ](#session). |
| `session_token_expired` | Xem `session_refreshed` để biết đã lấy được token mới hay chưa. Kiểm tra kết quả lệnh cũ trước khi thực hiện thao tác ghi khác. |
| `session_refresh_failed` | Kiểm tra phiên, kết nối và `retry_after` nếu có. Việc làm mới có khoảng chờ 30 giây. |
| `account_closed` | Dừng tác vụ đang giữ transport cũ. Mở vòng đời mới nếu vẫn cần chạy. |

Khi máy chủ báo token CSRF hết hạn, các yêu cầu đồng thời dùng chung lần làm mới và `data_fb` được cập nhật tại chỗ nếu thành công. Chỉ truy vấn GraphQL batch đủ điều kiện và được đánh dấu chỉ đọc mới tự chạy lại tối đa một lần. Với thao tác gửi gặp timeout hay [kết quả chưa rõ](#errors), đối chiếu trạng thái giao tin trước khi thử lại để tránh gửi trùng.
