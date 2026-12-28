# Forwarding messages to a webhook

`WebhookAdapter` forwards text messages from [MessengerBot](#bot) to your HTTP service. That service can use a `reply_token` to answer the original message through `POST /reply`. The bot binds the token to the account and chat when it receives the message.

## Start the bot and choose a receiver {#webhooks-start}

From the root of the v{{version}} source checkout, install the extras used by the [webhook example]({{source}}/examples/04_webhook_bot.py). You can omit `redis-storage` for a single process.

```bash
python -m pip install "fbchat-v2[encrypted-storage,webhook,redis-storage]=={{version}}"
fbchat bridge install
```

After [signing in](#session), supply `FB_WEBHOOK_URL` and `FB_WEBHOOK_SECRET` through private process configuration. Use a dedicated random webhook key of at least 32 bytes when encoded as UTF-8. Set `FB_REDIS_URL` only for [cross-worker replies](#webhooks-redis).

```bash
python examples/04_webhook_bot.py
```

The bot listens on `127.0.0.1:8765` for `/reply` and the [monitoring routes](#observability). Set `FB_WEBHOOK_URL` to your **event receiver**. Use HTTPS and omit credentials and fragments from the URL. The adapter permits HTTP only on loopback and does not follow redirects.

> [!WARNING]
> For E2EE messages, your receiver gets **decrypted text**. Connect only a service authorized to process it. Restrict access to `/reply`, disable request body logging and keep monitoring routes private. Router middleware does not filter the `on_message` callbacks used by the adapter.

## Verify the signature before parsing JSON {#webhooks-signatures}

An event has five fields, `type`, `account`, `e2ee`, `text` and `reply_token`. The `account` field holds the bot alias. Cookies, session credentials and JIDs stay out of the payload. The adapter drops text longer than 4,096 characters.

| Header | What the receiver checks |
| --- | --- |
| `X-Fbchat-Timestamp` | Read Unix time in seconds and check it against the receiver's clock. The default window is 300 seconds. |
| `X-Fbchat-Signature` | Compare the `sha256=<hex>` signature over the ASCII prefix `fbchat-v1.event.<timestamp>.` followed by the **original body bytes**. |
| `X-Fbchat-Delivery` | This ID stays the same across attempts. The HMAC does not cover this header. |

Use case-insensitive header lookup. Limit the request size before reading the body and preserve the original bytes until you [compare the HMAC](https://docs.python.org/3/library/hmac.html#hmac.compare_digest). This receiver function uses the same key and time window as the adapter.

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

Map `PermissionError` to HTTP 401 and invalid data to 400. After verification, record which events you have accepted so your application can skip duplicates. A digest of the token from the signed body can help identify repeats even if the header ID changes. Return 2xx once the event is safely stored, including for repeats of a stored event.

## Sign a single-use reply {#webhooks-reply}

Use `reply` in the signature prefix and send the exact bytes you signed. The body contains only the event's `reply_token` and `text` of 1 to 4,096 characters, including at least one non-whitespace character. This function uses the imports and `secret` above and assumes the receiver runs on the same host as the bot.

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

For separate hosts, configure a fixed internal HTTPS URL for the bot. Keep the destination independent of message text. The `/reply` route accepts uncompressed `application/json` and checks the timestamp and signature before using the token. The default lifetime is 300 seconds from issuance.

| HTTP | What to do |
| --- | --- |
| `200 acknowledged` | The bridge returned a message ID. A read receipt is a [separate event](#bot-receipts). |
| `202 delivery_unknown` | Delivery is uncertain. Check the outcome before considering a resend. |
| `400`, `401`, `415` | Check the JSON fields, timestamp, key, signing purpose, original bytes and content type. |
| `413` | Keep the body below 32 KiB. Use `ensure_ascii=False` to encode Unicode text and emoji in UTF-8 and sign those exact bytes. |
| `410 reply_expired` | Stop using the token. It expired, was consumed or is missing from the store. |
| `503 not_ready` | Wait for readiness, then retry within a fixed limit while the token is valid. |
| `502 reply_failed`, `503 storage_unavailable`, `504 relay_timeout` | Check the bridge, Redis and queue. Retrying can duplicate a message if the worker already started sending. |

## Control retries {#webhooks-retry}

`WebhookRetryPolicy` applies to **outbound events from the bot**. Defaults allow up to 3 attempts including the first, 8 seconds per attempt and 32 concurrent deliveries. Transport errors, timeouts and HTTP 408, 429, 500, 502, 503 and 504 are eligible for retry. Delays use exponential backoff starting at 0.5 seconds with jitter. For 429 and 503 the adapter honors `Retry-After` up to 15 seconds.

Each attempt signs the current timestamp with the same body, token and delivery ID. The adapter stops if the next delay would reach the token deadline. A timeout can happen after the receiver accepts a message. Use the [webhook counters](#observability-metrics) to distinguish retries from final failures.

## Route replies across workers with Redis {#webhooks-redis}

With in-memory storage, send `/reply` to the process that issued the token. For multiple workers use Redis Server 6.0.9 or later so [`WATCH` detects expired keys](https://redis.io/docs/latest/develop/using-commands/transactions/#watch-explained). Pass `BotManager(..., redis=client, namespace="prod")` to `WebhookAdapter` to share its connection and namespace. Use the same webhook secret, `token_ttl` and `max_pending` on all processes.

1. The adapter deduplicates events by account and message ID. It stores encrypted routing metadata and keeps incoming message text out of the token store.
2. Any HTTP process with the same configuration can accept `/reply`, including a standalone ingress using `WebhookAdapter((), redis=client, ...)`. If the bot is remote, the adapter forwards the encrypted command to the [worker holding the account](#deploy-workers). Commands run in sequence per account and can run concurrently across accounts.
3. The worker temporarily claims the token, checks ownership using `WATCH` and marks it used with `SET XX KEEPTTL` immediately before calling the bot. A crash after this point consumes the token even if the message never leaves the worker. This choice favors preventing duplicate sends.

Each queue holds up to 1,024 pending IDs by default. Check `LLEN <namespace>:webhook:outbox:v2:<account>` when processing slows. If the queue remains full after expired commands at the front are cleared, the new request returns `503 storage_unavailable` and leaves its token intact. When upgrading from a protocol older than v2.4.2, drain outstanding commands and switch the HTTP services and workers to `ready:v2` and `outbox:v2` together.
