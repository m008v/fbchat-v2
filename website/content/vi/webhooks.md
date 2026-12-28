# Gửi sự kiện qua webhook

`WebhookAdapter` chuyển tin văn bản từ [MessengerBot](#bot) đến dịch vụ của bạn qua HTTP. Dịch vụ có thể dùng một `reply_token` để trả lời đúng tin gốc qua `POST /reply`. Token gắn với tài khoản và cuộc trò chuyện ngay khi bot nhận tin.

## Chạy bot và chọn nơi nhận {#webhooks-start}

Từ thư mục gốc của bản mã nguồn v{{version}}, cài các gói cho [ví dụ webhook]({{source}}/examples/04_webhook_bot.py). Có thể bỏ `redis-storage` nếu chỉ chạy một tiến trình.

```bash
python -m pip install "fbchat-v2[encrypted-storage,webhook,redis-storage]=={{version}}"
fbchat bridge install
```

Sau khi [đăng nhập](#session), cấp `FB_WEBHOOK_URL` và `FB_WEBHOOK_SECRET` qua cấu hình riêng của tiến trình. Chọn khóa ngẫu nhiên dài ít nhất 32 byte sau khi mã hóa UTF-8, dùng riêng cho webhook. Chỉ đặt `FB_REDIS_URL` khi cần [chuyển tiếp giữa các worker](#webhooks-redis).

```bash
python examples/04_webhook_bot.py
```

Bot mở `127.0.0.1:8765` cho `/reply` và [các route giám sát](#observability). `FB_WEBHOOK_URL` trỏ đến dịch vụ **nhận sự kiện** mà bạn quản lý. Dùng HTTPS, bỏ thông tin đăng nhập và fragment khỏi URL. Adapter chỉ cho phép HTTP trên loopback và không theo chuyển hướng.

> [!WARNING]
> Với tin E2EE, dịch vụ nhận được **văn bản đã giải mã**. Chỉ nối webhook với dịch vụ được phép xử lý nội dung này. Giới hạn đường vào `/reply`, tắt ghi nội dung yêu cầu và giữ các route giám sát trong mạng riêng. Middleware của router không lọc các callback `on_message` mà adapter sử dụng.

## Xác minh chữ ký trước khi đọc JSON {#webhooks-signatures}

Sự kiện mang đúng năm trường `type`, `account`, `e2ee`, `text` và `reply_token`. `account` là bí danh của bot. Cookie, thông tin phiên và JID nằm ngoài payload. Adapter bỏ qua tin văn bản dài hơn 4.096 ký tự.

| Header | Cách xử lý ở dịch vụ nhận |
| --- | --- |
| `X-Fbchat-Timestamp` | Đọc Unix time theo giây, kiểm tra độ lệch với đồng hồ máy nhận. Cửa sổ mặc định là 300 giây. |
| `X-Fbchat-Signature` | So sánh chữ ký `sha256=<hex>` tính từ tiền tố ASCII `fbchat-v1.event.<timestamp>.` nối với **byte gốc** của body. |
| `X-Fbchat-Delivery` | ID giữ nguyên qua các lần thử. Chữ ký HMAC không bao phủ header này. |

Tra cứu tên header không phân biệt chữ hoa và chữ thường. Giới hạn kích thước yêu cầu trước khi đọc body và giữ nguyên byte cho đến khi [so sánh HMAC](https://docs.python.org/3/library/hmac.html#hmac.compare_digest) xong. Hàm sau dành cho dịch vụ nhận, dùng cùng khóa và thời hạn với adapter.

```python
import hmac
import json
import os
import re
import time

from fbchat_v2.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign_webhook

secret = os.environ["FB_WEBHOOK_SECRET"].encode("utf-8")
if len(secret) < 32:
    raise ValueError("Webhook key too short")


def verify_event(headers, raw: bytes) -> dict:
    stamp = headers.get(TIMESTAMP_HEADER, "")
    signature = headers.get(SIGNATURE_HEADER, "")
    if not re.fullmatch(r"[0-9]{1,12}", stamp):
        raise PermissionError
    if not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
        raise PermissionError
    timestamp = int(stamp)
    expected = sign_webhook(secret, timestamp, "event", raw)
    if abs(time.time() - timestamp) > 300 or not hmac.compare_digest(
        signature, expected
    ):
        raise PermissionError

    event = json.loads(raw)
    if not isinstance(event, dict) or event.get("type") != "message":
        raise ValueError("Invalid event")
    if not isinstance(event.get("account"), str) or not isinstance(
        event.get("e2ee"), bool
    ):
        raise ValueError("Invalid account or channel")
    text = event.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise ValueError("Invalid text")
    token = event.get("reply_token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", token):
        raise ValueError("Invalid reply token")
    return event
```

Chuyển `PermissionError` thành HTTP 401 và lỗi dữ liệu thành 400. Sau khi xác thực, lưu dấu sự kiện đã tiếp nhận để tránh xử lý lặp trong ứng dụng. Có thể dùng dấu băm của token trong body đã ký để đối chiếu nếu ID ở header thay đổi. Trả 2xx ngay khi lưu thành công, kể cả khi nhận lại một sự kiện đã lưu.

## Ký phản hồi một lần {#webhooks-reply}

Dùng `reply` trong tiền tố chữ ký và gửi đúng dãy byte đã ký. Body chỉ có `reply_token` từ sự kiện và `text` từ 1 đến 4.096 ký tự, có ít nhất một ký tự khác khoảng trắng. Hàm này dùng các import và biến `secret` ở trên, với địa chỉ dành cho dịch vụ chạy cùng máy với bot.

```python
import httpx


async def reply(client: httpx.AsyncClient, token: str, text: str) -> httpx.Response:
    body = json.dumps(
        {"reply_token": token, "text": text}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        TIMESTAMP_HEADER: str(timestamp),
        SIGNATURE_HEADER: sign_webhook(secret, timestamp, "reply", body),
    }
    return await client.post(
        "http://127.0.0.1:8765/reply",
        content=body,
        headers=headers,
        follow_redirects=False,
        timeout=15.0,
    )
```

Nếu hai dịch vụ ở khác máy, cấu hình cố định URL HTTPS nội bộ của bot. Tránh lấy URL đích từ tin nhắn. `/reply` nhận `application/json` không nén, kiểm tra thời gian và chữ ký trước khi dùng token. Mặc định token hết hạn sau 300 giây kể từ lúc cấp.

| HTTP | Cách xử lý |
| --- | --- |
| `200 acknowledged` | Bridge trả về ID tin. Việc người nhận đọc tin là một [sự kiện riêng](#bot-receipts). |
| `202 delivery_unknown` | Kết quả gửi chưa rõ. Đối chiếu trước khi cân nhắc gửi lại. |
| `400`, `401`, `415` | Kiểm tra trường JSON, thời gian, khóa, mục đích ký, byte gốc và kiểu nội dung. |
| `413` | Giữ body dưới 32 KiB. Dùng `ensure_ascii=False` để gửi tiếng Việt và emoji dưới dạng UTF-8 rồi ký chính các byte đó. |
| `410 reply_expired` | Dừng dùng token đã hết hạn, đã dùng hoặc không còn trong kho. |
| `503 not_ready` | Chờ bot sẵn sàng rồi thử lại có giới hạn nếu token còn hạn. |
| `502 reply_failed`, `503 storage_unavailable`, `504 relay_timeout` | Kiểm tra bridge, Redis và hàng đợi. Nếu worker đã bắt đầu gửi, thử lại có thể gây trùng tin. |

## Kiểm soát lần thử lại {#webhooks-retry}

`WebhookRetryPolicy` áp dụng cho chiều **bot gửi sự kiện**. Mặc định adapter thử tối đa 3 lần tính cả lần đầu, mỗi lần tối đa 8 giây, tối đa 32 lượt chuyển đồng thời. Lỗi kết nối, timeout và HTTP 408, 429, 500, 502, 503, 504 có thể được thử lại. Thời gian chờ tăng theo cấp số nhân từ 0,5 giây, có độ lệch ngẫu nhiên. Với 429 và 503, `Retry-After` được xét tới tối đa 15 giây.

Mỗi lần thử ký lại theo thời gian hiện tại và giữ nguyên body, token cùng ID chuyển. Nếu phải chờ đến lúc token hết hạn, adapter dừng. Timeout có thể xảy ra sau khi dịch vụ đã nhận tin. Theo dõi [bộ đếm webhook](#observability-metrics) để phân biệt lần thử lại với sự kiện thất bại cuối cùng.

## Trả lời qua worker khác bằng Redis {#webhooks-redis}

Với kho trong bộ nhớ, đưa `/reply` về đúng tiến trình đã cấp token. Khi chạy nhiều worker, dùng Redis Server từ 6.0.9 để [`WATCH` nhận biết khóa hết hạn](https://redis.io/docs/latest/develop/using-commands/transactions/#watch-explained). Truyền `BotManager(..., redis=client, namespace="prod")` vào `WebhookAdapter` để dùng chung kết nối và namespace. Các tiến trình dùng cùng khóa webhook, `token_ttl` và `max_pending`.

1. Adapter loại bỏ sự kiện trùng theo cặp tài khoản và ID tin, lưu thông tin đích đã mã hóa và không lưu nội dung tin đến trong kho token.
2. Bất kỳ tiến trình HTTP nào cùng cấu hình cũng có thể nhận `/reply`, kể cả tiến trình chỉ chạy `WebhookAdapter((), redis=client, ...)`. Nếu bot ở máy khác, adapter chuyển lệnh đã mã hóa đến [worker giữ tài khoản](#deploy-workers). Mỗi tài khoản xử lý tuần tự, các tài khoản khác nhau có thể chạy song song.
3. Worker tạm giữ token, kiểm tra quyền giữ bằng `WATCH` rồi dùng `SET XX KEEPTTL` đánh dấu đã dùng ngay trước khi gọi bot. Nếu worker dừng sau bước này, token vẫn mất hiệu lực dù tin có thể chưa gửi. Cơ chế này ưu tiên tránh gửi trùng.

Mặc định mỗi hàng đợi chứa tối đa 1.024 ID đang chờ. Kiểm tra `LLEN <namespace>:webhook:outbox:v2:<account>` khi xử lý chậm. Nếu hàng vẫn đầy sau khi dọn lệnh hết hạn ở đầu hàng, yêu cầu mới nhận `503 storage_unavailable` và giữ nguyên token. Khi nâng cấp từ giao thức trước v2.4.2, đợi lệnh cũ hoàn tất rồi chuyển cả worker và dịch vụ HTTP sang giao thức `ready:v2`, `outbox:v2` cùng đợt.
