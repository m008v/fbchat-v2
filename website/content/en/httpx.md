# HTTPX connections, proxies and send limits

For a few queries on an [existing session](#session), pass an `httpx.AsyncClient` to functions that accept `client=`. For long-running tasks, `AccountTransport` manages connections, tokens and send limits per account. [`MessengerBot`](#bot) opens its own transport inside `run()`.

## Reuse an HTTP client and set timeouts {#httpx-client}

This example counts the notifications in the returned list using `data_fb` from `dataGetHome`. If you have more queries for this account, share the `client` within the same `async with` block to reuse connections.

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

[HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/) apply to separate phases. The example allows 2 seconds to acquire a pooled connection, 5 seconds to connect and 15 seconds to read or write each chunk. `asyncio.wait_for` sets a 20-second deadline for the call and requests cancellation when the deadline expires.

- With `client=`, requests that omit a timeout inherit the client's settings. An explicit `timeout=None` disables the HTTPX timeouts for that request.
- When the library creates the client, the HTTP layer defaults to 60 seconds for requests without an explicit timeout. The home page request that opens a session sets its own 30-second timeout.
- `dataGetHome` accepts cookies or `storage=`. To manage connections from the moment you open the session, use `AccountTransport` as shown next.

## Keep one transport per account {#httpx-account}

Supply `FB_COOKIES` through [private process configuration](#security). This function opens a session, reads notifications and closes the pool on exit. In a long-running application, keep the account's operations inside this block until the last task has stopped.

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

Create a fresh transport for each session lifecycle and stay on the same event loop. It uses HTTP/2 when available, with a default limit of 16 connections and up to 8 idle keep-alive connections. For Facebook APIs inside this block, omit `client=` and use the `data_fb` you opened here. Supplying a second client, different cookies or a different proxy can cause rejection before a request leaves the process.

## Choose a proxy for HTTP, MQTT and the bridge {#httpx-proxy}

Install the `socks` extra for SOCKS5.

```bash
python -m pip install "fbchat-v2[socks]=={{version}}"
```

Use a URL with a host and port, such as `socks5://127.0.0.1:1080` for a local proxy. Omit the path, query and fragment. Keep URLs containing credentials in a secret store and out of error logs.

| Connection | Configuration |
| --- | --- |
| `AccountTransport` and the Go bridge | Support `http://`, `https://` and `socks5://`. The example above passes `FB_HTTP_PROXY` to `proxy=`. The transport sets `trust_env=False`. |
| [`listeningEvent` using Paho MQTT](#mqtt) | Accepts `http://` and `socks5://`. The configuration rejects `https://` proxies. |
| [`listeningE2EEEvent`](#e2ee-listener) and `listeningEvent` inside a transport | The listener inherits the account proxy. An explicit `proxy=` must match the active proxy. |
| Application-owned `httpx.AsyncClient` | Set `proxy=` on the client at construction time. The application closes the client. |

In v{{version}}, the library's HTTP layer closes a SOCKS5 stream when proxy negotiation or TLS fails before the pool takes ownership. With your own client, use `async with` or `await client.aclose()` even when cancelling a task.

## Distinguish local send limits from server throttling {#httpx-limits}

`SendRateLimit()` keeps its counters in transport memory. HTTP, MQTT and bridge sends that use the transport share the same limits. The table describes the library defaults. Facebook can impose its own limits.

| Scope | Refill rate | Maximum burst |
| --- | --- | --- |
| Per chat | 1 send/second | 3 |
| Per account | 5 sends/second | 10 |

With a full allowance, the account can send three messages to one chat in quick succession. A fourth must wait for that chat to refill even if the account has capacity elsewhere. A multi-target operation spends one account token per distinct destination. With the defaults, a request with more than 10 distinct destinations exceeds `account_burst` and raises `ValueError` even after waiting. `max_threads` limits the number of chats tracked and defaults to 1,024. [Redis coordinates workers](#deploy-workers), while limits stay local to the process holding the account.

When the server returns 429 or 503 with `Retry-After`, the transport applies a cooldown to the account. A 429 without a valid delay defaults to 60 seconds. The account resumes with one send available after the cooldown.

## Handle errors before retrying {#httpx-errors}

Inspect `exc.reason` when catching `TransportError`. Functions such as `_notification.func` may also return an error dictionary, so check `success` as in both examples above. For `_send_e2ee.api`, inspect `payload["error-code"]` and `payload.get("retry_after")` in an error result.

| `reason` | Next step |
| --- | --- |
| `local_rate_limited` | Pause the send queue for `retry_after`. Bound the number of attempts. |
| `rate_limited` | Pause requests for the entire account for `retry_after` seconds. |
| `auth_required` | Complete Facebook's authentication step and open a new transport with a [valid session](#session). |
| `session_token_expired` | Check `session_refreshed` to see whether a new token was obtained. Check the previous operation's outcome before another write. |
| `session_refresh_failed` | Check the session, connectivity and `retry_after` if present. Refresh attempts have a 30-second cooldown. |
| `account_closed` | Stop tasks holding the old transport. Start a new lifecycle if work remains. |

When the server reports an expired CSRF token, concurrent requests share a refresh and `data_fb` is updated in place on success. Only eligible GraphQL batch queries marked read-only replay automatically, at most once. For a send that times out or has an [uncertain outcome](#errors), verify the delivery state before retrying to avoid duplicate messages.
