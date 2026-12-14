# Vận hành bot và kết nối webhook

## Một hoặc nhiều tài khoản

`MessengerBot` quản lý vòng đời session, router sự kiện và listener cho một tài
khoản. `on_message` hỗ trợ đăng ký nhiều callback nhận tin văn bản từ người khác.
Từ `2.4.0`, `MessengerBot` tích hợp sẵn `BotRouter`, middleware, sub-router và
`BotContext` để xử lý lệnh (`@bot.command`), tệp đính kèm (`@bot.on_attachment`),
cảm xúc (`@bot.on_reaction`), sửa/thu hồi (`@bot.on_edit`, `@bot.on_unsend`),
trạng thái đang nhập (`@bot.on_typing`) và đã xem (`@bot.on_read_receipt`).
Khi tự gửi bằng `send_text`, truyền thread ID dạng số cho tin thường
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

## Router sự kiện, lệnh và middleware

Dùng `BotRouter` cùng `BotContext` để tách nhóm lệnh, gắn middleware kiểm tra
quyền hoặc thao tác trực tiếp qua Go bridge (`reply`, `react`, `typing`, `edit`,
`unsend`, `send_image`, `send_file`, `download_attachment`):

```python
from fbchat_v2 import BotContext, BotRouter, EnvSessionStorage, MessengerBot

admin_router = BotRouter()


@admin_router.command("ping", aliases=("p",))
async def handle_ping(ctx: BotContext) -> None:
    await ctx.typing(True)
    await ctx.react("👍")
    await ctx.reply("pong")


@admin_router.on_attachment(attachment_type="image")
async def handle_image(ctx: BotContext) -> None:
    raw = await ctx.download_attachment()
    await ctx.reply(f"Đã nhận ảnh ({len(raw)} byte).")


bot = MessengerBot("support", storage=EnvSessionStorage("FB_COOKIES"))
bot.include_router(admin_router)


@bot.use
async def guard(ctx: BotContext, call_next) -> None:
    ctx.state["account"] = ctx.event.account
    await call_next()
```

Xem ví dụ hoàn chỉnh trong [examples/05_framework_bot.py](../../examples/05_framework_bot.py).

### Xác nhận đã giao, đã đọc và đã mở nội dung

Từ bản nguồn `2.4.1`, mỗi lượt xác nhận E2EE chỉ gọi mỗi handler khớp một lần.
Router chỉ xét 256 phần tử đầu của `messageIds` và dừng sớm khi đã giữ được
64 ID hợp lệ khác nhau. Mọi phần tử đều tính vào giới hạn 256, kể cả ID lỗi,
rỗng hoặc trùng. Router bỏ ID chứa ký tự điều khiển ASCII (kể cả `DEL`),
cắt khoảng trắng hai đầu rồi loại ID rỗng và ID trùng. `ctx.event.message_ids`
giữ thứ tự xuất hiện đầu tiên. `ctx.event.message_id` là ID đầu tiên sau khi lọc.

| `data.type` của E2EE | `ctx.event.receipt_type` | Đăng ký trên `MessengerBot` |
|---|---|---|
| `""` | `delivered` | `@bot.on_event("delivery_receipt")` |
| `"read"` | `read` | `@bot.on_read_receipt()` |
| `"played"` | `played` | `@bot.on_event("played_receipt")` |
| `"sender"` | `sender` | `@bot.on_event("delivery_receipt")` |
| `"read-self"` | `read-self` | `@bot.on_read_receipt()` |
| `"played-self"` | `played-self` | `@bot.on_event("played_receipt")` |

Ba dòng cuối là xác nhận từ thiết bị của chính tài khoản. Bot chỉ chuyển chúng
khi bật `MessengerBot(..., include_self_events=True)` (tương ứng với
`include_self=True` trong parser). Nếu chỉ quan tâm đến lượt đọc của người nhận,
hãy giữ cấu hình mặc định. Router bỏ qua xác nhận E2EE thiếu loại, có loại chưa
hỗ trợ hoặc không chứa ID hợp lệ.

Tin thường vẫn gọi `@bot.on_read_receipt()` với `receipt_type="read"`.
Dùng `watermark_ts` làm mốc đã đọc của hội thoại. `message_ids` là tuple rỗng.

## Health và metrics

`create_health_app(manager)` trong `fbchat_v2.webhook` tạo hai route. Chạy
`python -m pip install "fbchat-v2[webhook]"` (hoặc `python -m pip install -e ".[webhook]"` khi chạy từ checkout) để cài HTTP adapter.

| Route | Phản hồi |
|---|---|
| `GET /healthz` | HTTP 200 khi toàn bộ tài khoản được gán cho worker sẵn sàng. HTTP 503 nếu có tài khoản chưa sẵn sàng hoặc shard rỗng. |
| `GET /livez` | HTTP 200 khi không có tài khoản rơi vào `auth_required`, `fatal` hoặc `lease_lost` (shard rỗng vẫn trả 200 để tránh restart sai pod standby). HTTP 503 nếu tiến trình mất lease hoặc kẹt trạng thái lỗi. |
| `GET /metrics` | Prometheus text với số tin nhận, số tin gửi được xác nhận, bộ đếm webhook (`fbchat_webhook_forwarded_total`, `fbchat_webhook_retries_total`, `fbchat_webhook_failures_total`), số lượt reconnect, số event rơi khỏi queue, histogram độ trễ Go RPC và trạng thái kết nối. |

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
        "fbchat.webhook.forwarded",
        "fbchat.webhook.retries",
        "fbchat.webhook.failures",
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

## Webhook, retry outbound và Redis phân tán

Ví dụ `examples/04_webhook_bot.py` dùng kho phiên của CLI và hỗ trợ bật Redis
bằng `FB_REDIS_URL`. Sau khi cài
`python -m pip install "fbchat-v2[encrypted-storage,redis-storage,webhook]"`
(hoặc `-e ".[encrypted-storage,redis-storage,webhook]"` từ checkout) và đăng nhập,
cấp `FB_WEBHOOK_URL` cùng `FB_WEBHOOK_SECRET` từ secret manager rồi chạy ví dụ.
App lắng nghe `127.0.0.1:8765`. Route metrics và health phù hợp với mạng vận
hành riêng.

Adapter gửi tin văn bản tới URL HTTPS đã cấu hình. Payload gửi đi chỉ có
`type`, alias `account`, cờ `e2ee`, `text` và `reply_token`. Dịch vụ nhận
cần được phép xử lý nội dung đó. Adapter không đưa cookie, token phiên,
ID hội thoại hay JID vào payload. Mỗi event có `X-Fbchat-Delivery` cố định
qua các lần retry và được bảo vệ bằng `WebhookRetryPolicy` (backoff mũ kèm
jitter, tôn trọng `Retry-After` trên HTTP 429/503 và giới hạn `max_concurrency`).

Hai chiều cùng ký **byte body gốc** bằng HMAC-SHA256 với khóa tối thiểu 32
byte. Header `X-Fbchat-Timestamp` là Unix time tính theo giây. Header
`X-Fbchat-Signature` có dạng `sha256=<hex>`. Dữ liệu đầu vào cho HMAC là
tiền tố ASCII `fbchat-v1.event.<timestamp>.` nối với body khi xác minh event,
và `fbchat-v1.reply.<timestamp>.` nối với body khi ký reply.
`fbchat_v2.webhook.sign_webhook` có thể dùng ở consumer Python.

Để trả lời, gửi JSON `{"reply_token":"…","text":"…"}` qua `POST /reply`
với hai header đã ký. Token hết hạn sau năm phút (`token_ttl`, mặc định 300s) và
chỉ dùng một lần. Account, hội thoại và tin nguồn lấy từ event mà token đại diện.
Nếu bridge báo chưa xác nhận kết quả gửi, API trả HTTP 202 với `delivery_unknown`.

Khi truyền `redis` (hoặc truyền `BotManager(..., redis=client)` vào
`WebhookAdapter`), adapter tự chuyển sang chế độ phân tán đa worker:

- Kho `reply_token` được mã hóa Fernet bằng khóa dẫn xuất từ `secret` và kiểm tra
  dùng một lần nguyên tử (`GETDEL`) trên Redis, chỉ giữ siêu dữ liệu đích tối
  thiểu (không lưu nội dung tin nhắn đến vào Redis).
- Bất kỳ pod/worker nào (kể cả ingress HTTP không giữ bot với `WebhookAdapter((), ...)`)
  cũng có thể nhận `POST /reply` và tự động relay lệnh phản hồi đã mã hóa tới
  đúng worker đang giữ `MessengerBot.ready` cho tài khoản đó.
- Khóa chống trùng `(account, message_id)` tránh bắn webhook hai lần khi lease
  chuyển giao giữa worker active và standby.

```python
from redis.asyncio import Redis
from fbchat_v2 import BotManager, EnvSessionStorage, MessengerBot
from fbchat_v2.webhook import WebhookAdapter, WebhookRetryPolicy, create_health_app

redis_client = Redis.from_url("redis://127.0.0.1:6379/0")
bot = MessengerBot("support", storage=EnvSessionStorage("FB_COOKIES"))
manager = BotManager([bot], redis=redis_client)

app = create_health_app(manager)
WebhookAdapter(
    manager,
    endpoint="https://webhook.example.com/receive",
    secret=b"0" * 32,
    retry_policy=WebhookRetryPolicy(max_attempts=4, max_concurrency=16),
).attach(app)
```
