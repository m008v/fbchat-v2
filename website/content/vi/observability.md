# Theo dõi trạng thái và hiệu năng bot

Khi bot im lặng, hãy kiểm tra lần lượt khả năng nhận việc của worker, trạng thái từng tài khoản rồi đến số lượt gửi qua bridge. [`BotManager`](#deploy-accounts) cung cấp ba phương thức đồng bộ cho các bước này, gồm `health()`, `liveness()` và `prometheus()`.

## Phân biệt sẵn sàng và còn hoạt động {#observability-probes}

Cài extra `webhook` để dùng `create_health_app(manager)`. Hàm tạo ứng dụng `aiohttp` với ba route GET. Ứng dụng của bạn cần tự chạy và dừng tác vụ `manager.run()` cùng máy chủ HTTP. [Ví dụ 04]({{source}}/examples/04_webhook_bot.py) dùng `cleanup_ctx` cho việc này và gắn thêm [`POST /reply`](#webhooks-reply).

```bash
curl -i http://127.0.0.1:8765/healthz
curl -i http://127.0.0.1:8765/livez
curl -sS http://127.0.0.1:8765/metrics
```

| Route | Điều kiện và ý nghĩa |
| --- | --- |
| `/healthz` | 200 khi worker có tài khoản được gán và tất cả đều `ready`. Mỗi bot cần listener, trạng thái `connected` và quyền giữ tài khoản còn hạn nếu dùng Redis. Còn lại trả 503. |
| `/livez` | 503 nếu có tài khoản ở trạng thái `auth_required`, `fatal` hoặc `lease_lost`. Các trường hợp khác trả 200, kể cả shard rỗng hoặc bot đang `standby`. |
| `/metrics` | Văn bản Prometheus 0.0.4 cho các tài khoản thuộc worker này. |

Dùng `/healthz` để quyết định đưa việc vào worker. Nếu nhận 503 ở đây nhưng `/livez` vẫn trả 200, xem `accounts` trong JSON. Một worker đang kết nối lại cần thời gian. Worker dự phòng có thể đang chờ [quyền giữ tài khoản](#deploy-workers). Shard rỗng trả về `accounts` rỗng. Khởi động lại liên tục trong ba tình huống này sẽ không giúp bot sẵn sàng nhanh hơn.

> [!NOTE]
> Các route do `create_health_app` tạo không có xác thực tích hợp. Giữ chúng trên loopback hoặc mạng giám sát riêng. Dùng bí danh như `support` để tránh đưa ID cá nhân vào nhãn `account`.

## Đọc số liệu Prometheus {#observability-metrics}

Các counter tích lũy trong tiến trình. Đọc `bot.metrics.snapshot()` khi cần kiểm tra tại chỗ. Khi theo dõi qua nhiều lần khởi động, dùng `rate` hoặc `increase` trên từng chuỗi trước khi cộng theo tài khoản.

| Metric | Tín hiệu vận hành |
| --- | --- |
| `fbchat_connection_state` | Nhãn `state` cho biết trạng thái hiện tại. Giá trị của mẫu hiện tại là 1. |
| `fbchat_messages_received_total` | Số tin listener nhận sau khi lọc trùng. Tin có thể chưa đến handler. |
| `fbchat_messages_sent_total` | Đếm lượt gửi qua bridge có `messageId`, loại trừ `deliveryStatus="unknown"`. Một số tệp E2EE có ID nhưng thiếu trạng thái ACK nên không thể dùng số này để đếm ACK. |
| `fbchat_reconnects_total` | Số lần chuyển sang kết nối lại. Kiểm tra mạng, proxy và trạng thái bridge nếu tăng liên tục. |
| `fbchat_dropped_events_total` | Kiểm tra handler chậm, hàng đợi đầy và tin webhook vượt 4.096 ký tự. `MessengerBot` mặc định có 128 chỗ chờ. |
| `fbchat_webhook_forwarded_total` | Số sự kiện dịch vụ nhận đã trả 2xx. |
| `fbchat_webhook_retries_total` | Số lần thử thêm sau lần chuyển đầu tiên. |
| `fbchat_webhook_failures_total` | Số lần chuyển thất bại sau khi adapter ngừng thử. |
| `fbchat_bridge_rpc_duration_seconds` | Histogram thời gian RPC, có các ngưỡng từ 0,005 đến 120 giây, `+Inf`, tổng thời gian và số lượt. |

Truy vấn PromQL sau giúp tìm tài khoản có sự kiện bị bỏ trong 5 phút gần nhất. Khi số này tăng cùng với lượt thử webhook, kiểm tra độ trễ của dịch vụ nhận vì callback chuyển tiếp chạy trước [router](#bot-routing).

```text
sum by (account) (increase(fbchat_dropped_events_total[5m])) > 0
```

Để ước tính thời gian RPC ở phân vị 95 theo tài khoản, giữ lại nhãn `le` khi cộng các bucket. So sánh với lưu lượng cùng thời điểm vì vài lượt RPC đơn lẻ có thể làm phân vị dao động mạnh.

```text
histogram_quantile(
  0.95,
  sum by (account, le) (rate(fbchat_bridge_rpc_duration_seconds_bucket[5m]))
)
```

## Chuyển số đo sang OpenTelemetry {#observability-otel}

Cài `opentelemetry-api` nếu ứng dụng chưa có. Cấu hình [MeterProvider và exporter](https://opentelemetry.io/docs/languages/python/instrumentation/) trong ứng dụng trước khi dùng đoạn sau. `BotMetrics` gọi hook đồng bộ với từng `MetricUpdate`. Hook có thể chạy trên luồng bridge nên chỉ ghi số đo và trả về ngay.

```python
from opentelemetry import metrics as otel

from fbchat_v2 import BotMetrics, MetricUpdate

meter = otel.get_meter("support.bot")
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
latency = meter.create_histogram("fbchat.bridge.rpc.duration", unit="s")


def record(point: MetricUpdate) -> None:
    attributes = {"account": "support"}
    if point.name == "fbchat.bridge.rpc.duration":
        latency.record(point.value, attributes)
    elif point.name in counters:
        counters[point.name].add(point.value, attributes)


support_metrics = BotMetrics(hook=record)
```

Tạo một đối tượng metrics cho mỗi bot. Gán nó qua `MessengerBot(..., metrics=support_metrics)` khi khởi tạo. Muốn xuất trạng thái kết nối, đọc `support_metrics.snapshot().connection_state` trong callback của observable gauge. Chỉ thêm nhãn có số lượng giá trị giới hạn, tránh nội dung tin, token và JID.
