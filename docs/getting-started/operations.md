# Vận hành bot và kết nối webhook

## Một hoặc nhiều tài khoản

`MessengerBot` quản lý vòng đời session và listener cho một tài khoản. Hàm
`on_message` nhận tin văn bản từ người khác. `reply` dùng lại đích và ID tin
đã nhận. Khi tự gửi bằng `send_text`, truyền thread ID dạng số cho tin thường
hoặc JID dạng chuỗi cho E2EE.

```python
import asyncio
import os

from fbchat_v2 import BotManager, EncryptedFileSessionStorage, MessengerBot


def account(name: str, settings: str) -> MessengerBot:
    return MessengerBot(
        name,
        storage=EncryptedFileSessionStorage(
            f".state/{name}.enc", key=os.environ[f"{settings}_SESSION_KEY"]
        ),
        proxy=os.environ.get(f"{settings}_PROXY") or None,
    )


async def main() -> None:
    support = account("support", "FB_SUPPORT")
    sales = account("sales", "FB_SALES")

    @support.on_message
    async def on_support(message):
        if message.text == "/ping":
            await support.reply(message, "pong")

    await BotManager([support, sales]).run()


if __name__ == "__main__":
    asyncio.run(main())
```

Nạp phiên hợp lệ của từng tài khoản vào kho tương ứng. Có thể đặt
`FB_SESSION_FILE` và `FB_SESSION_KEY` cho từng lần chạy `fbchat login`.
Proxy cố định áp dụng cho HTTP Python, kết nối thường và E2EE qua Go bridge.
Với SOCKS5, cài thêm extra `socks`.

Để chạy nhiều tiến trình, dùng `BotManager(bots, redis=client, shard_index=i,
shard_count=n)`. Các tiến trình dùng cùng danh sách alias, số shard và namespace.
Phân bổ alias cố định vào shard. Khi dùng Redis, mỗi alias có lease riêng.
Worker dừng khi mất lease và chỉ nhả lease của chính mình sau khi listener đã
dừng. `RedisSessionStorage` lưu phiên bằng key riêng cho mỗi alias. Ứng dụng
quản lý vòng đời Redis client. Quota vẫn nằm trong tiến trình đang giữ lease.

## Health và metrics

`create_health_app(manager)` trong `fbchat_v2.webhook` tạo hai route. Chạy
`python -m pip install -e ".[webhook]"` từ checkout để cài HTTP adapter.

| Route | Phản hồi |
|---|---|
| `GET /healthz` | HTTP 200 khi toàn bộ tài khoản được gán cho worker sẵn sàng. HTTP 503 nếu có tài khoản chưa sẵn sàng hoặc shard rỗng. |
| `GET /metrics` | Prometheus text với số tin nhận, số tin gửi được xác nhận, số lượt reconnect, số event rơi khỏi queue, histogram độ trễ Go RPC và trạng thái kết nối. |

Metrics chỉ dùng alias do operator đặt, trạng thái và số đo. Chọn alias như
`support` hoặc `sales`. App có thể truyền `BotMetrics(hook=record)` để nhận
metric mới ngay trong tiến trình, hoặc đọc `bot.metrics.snapshot()` khi scrape.
Hook có thể chạy trên thread bridge và cần trả về nhanh.

Ví dụ nối counter và histogram với OpenTelemetry đã được ứng dụng cấu hình.

```python
from opentelemetry import metrics as otel
from fbchat_v2 import BotMetrics

meter = otel.get_meter("fbchat")
counters = {
    name: meter.create_counter(name)
    for name in (
        "fbchat.messages.sent",
        "fbchat.messages.received",
        "fbchat.reconnects",
        "fbchat.events.dropped",
    )
}
rpc = meter.create_histogram("fbchat.bridge.rpc.duration", unit="s")


def record(point):
    if point.name == "fbchat.bridge.rpc.duration":
        rpc.record(point.value, {"account": "support"})
    else:
        counters[point.name].add(point.value, {"account": "support"})


support_metrics = BotMetrics(hook=record)
```

Truyền `support_metrics` vào `MessengerBot(..., metrics=support_metrics)`.
Đọc `snapshot().connection_state` trong callback của observable gauge nếu
muốn xuất trạng thái sang OpenTelemetry.

## Webhook và nhận reply

Ví dụ `examples/04_webhook_bot.py` dùng kho phiên của CLI. Sau khi cài
`python -m pip install -e ".[encrypted-storage,webhook]"` và đăng nhập, cấp `FB_WEBHOOK_URL`
cùng `FB_WEBHOOK_SECRET` từ secret manager rồi chạy ví dụ. App lắng nghe
`127.0.0.1:8765`. Route metrics và health phù hợp với mạng vận hành riêng.

Adapter gửi tin văn bản tới URL HTTPS đã cấu hình. Payload gửi đi chỉ có
`type`, alias `account`, cờ `e2ee`, `text` và `reply_token`. Dịch vụ nhận
cần được phép xử lý nội dung đó. Adapter không đưa cookie, token phiên,
ID hội thoại hay JID vào payload. Event chỉ chuyển một lần và không tự retry.

Hai chiều cùng ký **byte body gốc** bằng HMAC-SHA256 với khóa tối thiểu 32
byte. Header `X-Fbchat-Timestamp` là Unix time tính theo giây. Header
`X-Fbchat-Signature` có dạng `sha256=<hex>`. Dữ liệu đầu vào cho HMAC là
tiền tố ASCII `fbchat-v1.event.<timestamp>.` nối với body khi xác minh event,
và `fbchat-v1.reply.<timestamp>.` nối với body khi ký reply.
`fbchat_v2.webhook.sign_webhook` có thể dùng ở consumer Python.

Để trả lời, gửi JSON `{"reply_token":"…","text":"…"}` qua `POST /reply`
với hai header đã ký. Token hết hạn sau năm phút và chỉ dùng một lần.
Account, hội thoại và tin nguồn lấy từ event mà token đại diện. Nếu bridge
báo chưa xác nhận kết quả gửi, API trả HTTP 202 với `delivery_unknown`.
Kho token của adapter nằm trong tiến trình phục vụ đã phát event. Với nhiều
worker, route reply về đúng worker đã phát token.
