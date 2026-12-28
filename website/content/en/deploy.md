# Deploying and operating bots

Use Docker Compose to try the [starter bot](#first-bot) with one account. For an application with several accounts, create one [`MessengerBot`](#bot) per session and use `BotManager` to run them in a single process or distribute them across workers.

## Run one account with Docker Compose {#deploy-docker}

Start at the root of a v{{version}} Git checkout containing the [Dockerfile]({{source}}/Dockerfile) and [docker-compose.yml]({{source}}/docker-compose.yml). Set `FB_CHAT_JID` in the Compose environment to enable `/ping` in the intended chat. You can also set [`FB_HTTP_PROXY`](#httpx-proxy).

```bash
git submodule update --init --recursive bridge-e2ee/meta
docker compose config --quiet
docker compose build bot
docker compose run --rm bot fbchat login
docker compose run --rm bot fbchat doctor
docker compose up -d bot
docker compose logs --tail 50 bot
```

`fbchat doctor` checks the environment, bridge and session prerequisites. To verify the E2EE connection, send `/ping` from another account in the selected chat and look for `pong`. If there is no response, check the JID and the connection state in the logs.

The image builds a Go bridge matching the library version, records the binary's SHA-256 and runs `python -m fbchat_v2._starter` as UID 10001. Compose mounts the root filesystem read-only and uses `tmpfs` for `/tmp`. To run a custom bot, include your application code, install its extras and change the startup command. The sample container does not start an HTTP monitoring server.

> [!WARNING]
> The `fbchat-session` volume at `/app/.state` holds the encrypted session. The `fbchat-keys` volume at `/app/.config` holds the key. Protect and back up both separately. Use `docker compose stop bot` to stop the service. [`docker compose down -v`](https://docs.docker.com/reference/cli/docker/compose/down/) deletes both volumes.

## Isolate sessions for multiple accounts {#deploy-accounts}

When running Python directly, [install the bridge](#e2ee-setup) and the `encrypted-storage` extra. This example uses two session files and independent keys supplied by your secret manager. Run `fbchat login` once per account in the application's working directory. Set `FB_SESSION_FILE` and `FB_SESSION_KEY` for each login using the table.

| Alias | `FB_SESSION_FILE` | Variable supplying the value of `FB_SESSION_KEY` |
| --- | --- | --- |
| `support` | `.state/support.enc` | `FB_SUPPORT_SESSION_KEY` |
| `orders` | `.state/orders.enc` | `FB_ORDERS_SESSION_KEY` |

```python
import asyncio
import os

from fbchat_v2 import BotManager, EncryptedFileSessionStorage, MessengerBot


def account(alias: str) -> MessengerBot:
    prefix = "FB_" + alias.upper()
    return MessengerBot(
        alias,
        storage=EncryptedFileSessionStorage(
            f".state/{alias}.enc", key=os.environ[f"{prefix}_SESSION_KEY"]
        ),
        proxy=os.getenv(f"{prefix}_PROXY") or None,
    )


async def main() -> None:
    support = account("support")
    orders = account("orders")
    manager = BotManager([support, orders])
    await manager.run()


asyncio.run(main())
```

Attach a router to each bot before `manager.run()`. The example starts two listeners and waits for events. Each bot gets its own metrics. `BotManager` rejects duplicate aliases, session stores and shared `BotMetrics` instances. Aliases are 1 to 48 ASCII characters, start with a letter and contain only letters, digits, `_` or `-`. Choose role names over personal IDs because aliases appear in [metrics](#observability-metrics).

## Distribute accounts across workers {#deploy-workers}

`shard_count` is the total number of partitions and `shard_index` ranges from zero to one less than `shard_count`. The same alias list and shard count produce the same assignment. For two shards, run one worker at index 0 and another at index 1. For the aliases above, shard 0 gets `orders` and shard 1 gets `support`. Other aliases can land on the same shard and leave another empty.

For standby workers, install the `redis-storage` extra and share Redis, a namespace and the shard configuration. Run another worker at the same index to wait for ownership. Replace the `main` function above with this block, keeping the `account` helper and the final `asyncio.run(main())` call.

```python
from redis.asyncio import Redis


async def main() -> None:
    client = Redis.from_url(os.environ["FB_REDIS_URL"])
    try:
        manager = BotManager(
            [account("support"), account("orders")],
            redis=client,
            namespace="prod",
            shard_index=int(os.environ["SHARD_INDEX"]),
            shard_count=int(os.environ["SHARD_COUNT"]),
        )
        await manager.run()
    finally:
        await client.aclose()
```

Redis grants a 30-second lease per account at `<namespace>:account-lease:<alias>`. The owner waits 10 seconds between renewal attempts. A backup stays in `standby` while another worker holds the key. Every worker needs access to the correct session when it takes over. Passing Redis to the manager coordinates ownership. To store sessions in Redis, configure a separate [`RedisSessionStorage`](#session) for each account.

## Handle shutdown, restarts and failover {#deploy-restart}

- **Temporary disconnect.** Check the connection state and reconnect counter before restarting. The sample Compose service uses `on-failure:5`, which allows up to five restart attempts when the process exits with an error.
- **Lease loss.** If a lease expires or renewal fails, the worker blocks queued writes, stops its listener and enters `lease_lost`. Writes already in progress can still finish. Check their outcome before resending.
- **Authentication required.** For `auth_required`, check the session file and key, [sign in again](#session) if needed and restart the worker. Other accounts in the manager can keep running after one stops.
- **Graceful shutdown.** Stop accepting new work, drain in-flight commands, then cancel and await the `manager.run()` task before closing Redis. Watch [readiness and liveness](#observability-probes) per worker, especially when combining standbys with a [shared webhook](#webhooks-redis).
