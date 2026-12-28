# Upgrade to v{{version}}

Back up session files, keys and device state separately before changing versions. Stop the old worker before starting another for the same account. Start with the section that matches your installed version.

## From v2.4.x to v{{version}} {#migration-v24}

In the starter bot environment, upgrade the Python package and install the matching bridge. If you use `requirements.txt` or a lockfile, update the pin there so the next deployment keeps the new version.

These commands assume a CLI-managed bridge. With `FBCHAT_E2EE_BIN` set, replace that file and update `FBCHAT_E2EE_SHA256` if configured. In this case `bridge install` only verifies the specified file. If your application passes `binary_path=`, replace that executable and [check its RPC handshake directly](#e2ee-setup-method-2-compile-from-source) because `doctor` cannot see arguments in application code.

```bash
python -m pip install --upgrade "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
fbchat doctor
```

- Retain extras your application uses, such as `webhook` and `redis-storage`. For an HTTP-only application, upgrade the base package and skip the bridge steps.
- When upgrading a Redis relay from before v2.4.2, drain pending commands and switch [ingress and workers](#webhooks-redis) to the same queue protocol together.
- Check both HTTP `error=1` and bridge `deliveryStatus="unknown"` paths. HTTP 200 or a message ID alone cannot establish success.

## From v2.3.x {#migration-v23}

Match the bridge version to the installed `fbchat-v2` package. If you manage the connection, wait for [readiness](#e2ee-listener-start) before sending and create a new listener after shutdown. When adopting [BotRouter](#bot-routing), move one command at a time and remove the corresponding old reply path to prevent duplicate responses.

Review receipt handlers. Distinguish `delivery_receipt`, `read_receipt` and `played_receipt`. In a coroutine with a standalone E2EE sender, use `async with` and `await sender.asend(...)`.

## From v2.1 or v2.2 {#migration-v2-1-v2-2-api-checklist}

| Previous code | Change |
| --- | --- |
| Direct `dataGetHome(...)` call | Move it into an `async` function, add `await` and check for `None` |
| Import of `func_async` or `func_sync` | Use `await module.func(...)` for the corresponding feature |
| Synchronous `SendAPI.send(...)` call | Use `await sender.send(...)` in the loop or `send_blocking(...)` at a synchronous boundary |
| Waiting for a listener inside a callback | Run `connect_mqtt()` as a task and forward events to a [queue](#mqtt-consume) |
| Creating a client per operation | Share an [AsyncClient](#httpx-client) across functions accepting `client=` for the same account |

## Verify the upgrade {#migration-verify}

Run the [import check](#install-check-import-capability) and your application tests. For E2EE, try one [ping and pong](#first-bot-run), then shut down the bot. Restart the remaining workers after confirming there are no duplicate replies. To roll back, restore a compatible package, bridge, configuration and data together. Reconcile pending writes before resuming.
