# Monitoring bot health and performance

When a bot goes quiet, check whether the worker can take traffic, inspect each account's state, then check the bridge send counter. [`BotManager`](#deploy-accounts) exposes three synchronous methods for these checks, `health()`, `liveness()` and `prometheus()`.

## Distinguish readiness from liveness {#observability-probes}

Install the `webhook` extra to use `create_health_app(manager)`. It builds an `aiohttp` application with three GET routes. Your application starts and stops the `manager.run()` task alongside the HTTP server. [Example 04]({{source}}/examples/04_webhook_bot.py) uses `cleanup_ctx` for this lifecycle and attaches [`POST /reply`](#webhooks-reply).

```bash
curl -i http://127.0.0.1:8765/healthz
curl -i http://127.0.0.1:8765/livez
curl -sS http://127.0.0.1:8765/metrics
```

| Route | Conditions and meaning |
| --- | --- |
| `/healthz` | Returns 200 when the worker has assigned accounts and all are `ready`. Each bot needs a listener, a `connected` state and a valid lease if Redis is enabled. Otherwise returns 503. |
| `/livez` | Returns 503 if any account is in `auth_required`, `fatal` or `lease_lost`. All other cases return 200, including empty shards and bots in `standby`. |
| `/metrics` | Prometheus 0.0.4 text for accounts assigned to this worker. |

Use `/healthz` to decide when a worker can take traffic. If it returns 503 while `/livez` returns 200, inspect `accounts` in the JSON response. A reconnecting worker needs time. A standby may be waiting for an [account lease](#deploy-workers). An empty shard reports an empty `accounts` object. Repeated restarts will not resolve these conditions.

> [!NOTE]
> The routes created by `create_health_app` have no built-in authentication. Keep them on loopback or a private monitoring network. Use aliases like `support` to keep personal IDs out of the `account` label.

## Read Prometheus metrics {#observability-metrics}

Counters accumulate in the current process. Use `bot.metrics.snapshot()` for a local inspection. To track changes across restarts, apply `rate` or `increase` to each series before summing by account.

| Metric | Operational signal |
| --- | --- |
| `fbchat_connection_state` | The `state` label identifies the current connection state. The current sample has value 1. |
| `fbchat_messages_received_total` | Messages received by the listener after deduplication. They may still be waiting for a handler. |
| `fbchat_messages_sent_total` | Bridge sends with a `messageId`, excluding `deliveryStatus="unknown"`. Some E2EE media results have an ID without an explicit ACK, so this counter cannot measure ACKs. |
| `fbchat_reconnects_total` | Reconnection attempts. Check the network, proxy and bridge if this keeps rising. |
| `fbchat_dropped_events_total` | Look for slow handlers, full queues or webhook text exceeding 4,096 characters. `MessengerBot` defaults to 128 waiting slots. |
| `fbchat_webhook_forwarded_total` | Events the receiver accepted with a 2xx status. |
| `fbchat_webhook_retries_total` | Additional attempts after the first delivery attempt. |
| `fbchat_webhook_failures_total` | Deliveries that failed after the adapter stopped trying. |
| `fbchat_bridge_rpc_duration_seconds` | RPC latency histogram with bounds from 0.005 to 120 seconds, `+Inf`, a sum and a count. |

Use this PromQL query to find accounts with dropped events in the last five minutes. If this number rises alongside webhook retries, check receiver latency because the forwarding callback runs before the [router](#bot-routing).

```text
sum by (account) (increase(fbchat_dropped_events_total[5m])) > 0
```

To estimate 95th-percentile RPC latency by account, preserve the `le` label when summing buckets. Compare the result with request volume for the same period. A handful of calls can cause large swings in the percentile.

```text
histogram_quantile(
  0.95,
  sum by (account, le) (rate(fbchat_bridge_rpc_duration_seconds_bucket[5m]))
)
```

## Send measurements to OpenTelemetry {#observability-otel}

Install `opentelemetry-api` if your application does not already have it. Configure a [MeterProvider and exporter](https://opentelemetry.io/docs/languages/python/instrumentation/) in the application before using this example. `BotMetrics` calls the hook synchronously for each `MetricUpdate`. The hook may run on the bridge thread, so record the measurement and return promptly.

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

Create a separate metrics instance for each bot. Pass it to `MessengerBot(..., metrics=support_metrics)` at construction time. To export connection state, read `support_metrics.snapshot().connection_state` inside an observable gauge callback. Keep the set of label values small and omit message text, tokens and JIDs.
