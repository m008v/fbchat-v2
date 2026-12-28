# Python API reference

Look up imports, arguments and return types for `fbchat-v2=={{version}}`. The examples take `data_fb` from an [authenticated session](#session). Use `await` inside a [coroutine](#async-model) for asynchronous calls.

## Imports and sessions {#api-reference-core}

Import the public names in [`fbchat_v2.__all__`]({{source}}/package_templates/__init__.py) directly from `fbchat_v2`. Three names, `editMessage`, `changeTheme` and `createNotes`, refer to **modules**. Each module has its own `func` entry point.

| Import from `fbchat_v2` | Call | Result |
| --- | --- | --- |
| `dataGetHome` | `await dataGetHome(storage=store)` | Session dict or `None`. Check before reading `FacebookID`. |
| `EnvSessionStorage`, `FileSessionStorage`, `EncryptedFileSessionStorage` | `store.load()` | Cookie string or `None`. These methods are synchronous. |
| `RedisSessionStorage` | `await store.load()` | Cookie string or `None`. Requires the `redis-storage` extra. |
| `AccountTransport`, `SendRateLimit` | `async with AccountTransport(rate_limit=SendRateLimit())` | An [HTTPX](#httpx) context for one account. Call `dataGetHome` inside the block. |

The attributes `__version__`, `__author__` and `__license__` identify the installed package. Check the version before consulting the [session code]({{source}}/src/_core/_session.py) and [storage implementations]({{source}}/src/_core/_storage.py).

## Sending, receiving and uploading {#api-reference-messaging}

Import `SendAPI`, `listeningEvent`, `listeningE2EEEvent`, `E2EESendAPI`, `BridgeActions` and `ReconnectPolicy` from `fbchat_v2`. Import `_attachments` and `_message_requests` from `fbchat_v2._messaging`.

| Call | Return type and fields |
| --- | --- |
| `await SendAPI().send(data_fb, text, thread_id)` | Dict. On `success == 1`, read `payload["messageID"]`. On failure, inspect `payload["error-description"]` in the [send result](#send). |
| `await _attachments.func(paths, data_fb)` | Dict or `None`. Set `include_error=True` for [upload error details](#attachments). |
| `await _message_requests.func(data_fb)` | Dict. On success, `data["total_count"]` counts the entries. Use integer keys starting at `0` to access `senderID` and `snippet`. |
| `await mqtt.get_message(timeout=1)` | With `mqtt = listeningEvent(data_fb)` running, returns an [MQTT event](#mqtt) dict or `None` on timeout. |
| `await listener.send_e2ee_message(chat_jid, text)` | Dict from the [E2EE listener](#e2ee-listener). If `deliveryStatus == "unknown"`, `messageId` alone does not establish delivery. |
| `await E2EESendAPI(listener=listener).asend(chat_jid, text)` | Dict with `success`, `error` or `uncertain`. When `uncertain == 1`, `payload["retryable"]` is `False`. |
| `listener.actions` | A [`BridgeActions`](#bridge-actions) instance for the connected bridge. Fetch it again after reconnecting. |

[`E2EESendAPI`]({{source}}/src/_messaging/_send_e2ee.py) is also available as `sendingE2EEEvent`. Its `send` method is the synchronous counterpart to `asend`. For error details, this class uses the exact key `payload["error-decription"]`.

Both listeners run `connect_mqtt()` in a task and accept `reconnect_policy=ReconnectPolicy(max_attempts=5)` at construction. To shut down, use `await mqtt.disconnect()` for MQTT or `listener.stop()` for `listeningE2EEEvent`, then await the task.

## React to, edit and unsend messages {#api-reference-reaction-edit-unsend}

These three helpers work on regular messages. Call each independently with the target message ID. For an edit or unsend test, choose a test message sent by the current account. For encrypted messages, use the [E2EE bridge actions](#bridge-actions).

```python
from fbchat_v2 import editMessage
from fbchat_v2._messaging import _reactions, _unsend


async def react(data_fb, message_id, emoji, *, remove=False):
    action = "remove" if remove else "add"
    return await _reactions.func(data_fb, action, message_id, emoji)


async def edit(data_fb, message_id, new_text):
    result = await editMessage.func(data_fb, message_id, new_text)
    if result.get("success") != 1:
        raise RuntimeError("Edit request failed")
    return result["data"]["messageID"]


async def unsend(data_fb, message_id):
    result = await _unsend.func(message_id, data_fb)
    return result.get("success") == 1
```

| Library function | Return contract |
| --- | --- |
| [`_reactions.func`]({{source}}/src/_messaging/_reactions.py) | An `httpx.Response` after HTTP status checks. Supply the emoji even for removal. A 2xx response can still contain GraphQL errors. |
| [`editMessage.func`]({{source}}/src/_messaging/_editMessage.py) | Dict from `editMessage.editMessage`. `success == 1` confirms MQTT publication. Verify the updated text in the conversation. |
| [`_unsend.func`]({{source}}/src/_messaging/_unsend.py) | Dict with `success` or `error` and a `messages` field. The message ID comes before the session. |

## Chat themes and Messenger Notes {#api-reference-theme-messenger-notes}

`await changeTheme.listThemes(data_fb)` returns a dict with `data` and `total_count` on success. `findTheme` can match a partial name. This example checks the full name first and then passes the numeric theme ID. The change operation looks up the theme again, so check the reported ID after sending as well.

```python
from fbchat_v2 import changeTheme


async def apply_theme(data_fb, thread_id, name):
    if name.strip().lower() == "list":
        raise ValueError("Use listThemes to browse themes")
    match = await changeTheme.findTheme(data_fb, name)
    if match.get("success") != 1 or match["data"].get("name") != name:
        raise ValueError("Select an exact theme name")
    theme_id = str(match["data"]["id"])
    if not theme_id.isdecimal():
        raise ValueError("Expected a numeric theme ID")
    result = await changeTheme.changeTheme(data_fb, str(thread_id), theme_id)
    if result.get("success") != 1:
        raise RuntimeError("Theme request failed")
    if str(result["data"]["themeID"]) != theme_id:
        raise RuntimeError("Theme ID changed. Check the conversation.")
    return theme_id
```

[`changeTheme.changeTheme`]({{source}}/src/_messaging/_changeTheme.py) confirms that the request was published. Verify the theme in the conversation. For [Messenger Notes]({{source}}/src/_messaging/_createNotes.py), a successful `await createNotes.checkNote(data_fb)` reports only `data["has_notes"]`. To delete or replace a note, you need its ID.

```python
from fbchat_v2 import TransportError, createNotes


async def replace_note(data_fb, note_id, text):
    try:
        result = await createNotes.recreateNote(
            data_fb, note_id, text, privacy="FRIENDS"
        )
    except TransportError as exc:
        if getattr(exc, "deleted", False):
            raise RuntimeError("Old note deleted. Check the new note.") from exc
        raise
    if result.get("deleted"):
        raise RuntimeError("Old note deleted. Check the new note.")
    if result.get("success") != 1:
        raise RuntimeError("Note replacement failed")
    return result["data"]["created"]
```

> [!WARNING]
> `recreateNote` deletes the old note before creating its replacement. If creation fails, check the current state on Messenger before retrying. For a single operation, use `await createNotes.createNote(data_fb, text)` or `await createNotes.deleteNote(data_fb, note_id)`.

## Bots and event types {#api-reference-events}

Create `MessengerBot(name, storage=store)`, register a `BotRouter` with `bot.include_router(router)` and call `await bot.run()`. For multiple accounts, use `await BotManager(bots).run()`. Import all these classes from `fbchat_v2`.

`@bot.on_message` passes a `BotMessage` to the text handler. To receive attachment-only messages or other events, use `@bot.on_event(kind)`. The handler receives a `BotContext` and reads the `BotEvent` through `ctx.event`. The `target` is an integer for regular chats, a JID string for E2EE or `None` if the destination is missing.

| `EventKind` | Relevant `BotEvent` fields |
| --- | --- |
| `message` | `text`, `message_id`, `reply_to_id` and `attachments` containing `BotAttachment` objects. |
| `reaction` | `emoji` and `message_id`. `is_unreaction` is `True` on removal. |
| `edit`, `unsend` | The original `message_id`. Edits also expose `text` and `edit_count`. |
| `typing` | `is_typing` indicates whether the sender started or stopped typing. |
| `read_receipt`, `delivery_receipt`, `played_receipt` | Inspect `watermark_ts`, `message_ids` and `receipt_type` according to the event source. |

See the [types and event parser]({{source}}/src/_messaging/_router.py) for optional fields and defaults. The [framework example](#examples-framework) shows command and filter registration.

## Metrics and webhooks {#api-reference-operations}

| Import | Call | Result |
| --- | --- | --- |
| `fbchat_v2` | `BotMetrics(hook=callback)`, `bot.metrics.snapshot()` | The hook receives a `MetricUpdate`. The snapshot is a `MetricsSnapshot`. |
| `fbchat_v2` | `prometheus_metrics(metrics_by_account)`, `manager.prometheus()` | Prometheus text. `manager.health()` and `manager.liveness()` return dicts for [monitoring](#observability). |
| `fbchat_v2.webhook` | `create_health_app(manager)` | An `aiohttp.web.Application`. Use `WebhookAdapter` and `WebhookRetryPolicy` to integrate [webhooks](#webhooks). |
| `fbchat_v2.webhook` | `sign_webhook(secret, timestamp, purpose, body)` | Signature string. Both `secret` and `body` are bytes. Set `purpose` to `"event"` or `"reply"`. |

The [`fbchat_v2.webhook` module]({{source}}/package_templates/webhook.py) requires the `webhook` extra and exports the header names `DELIVERY_HEADER`, `TIMESTAMP_HEADER` and `SIGNATURE_HEADER`.

## Exceptions and error results {#api-reference-exceptions}

| Exception from `fbchat_v2` | What to check |
| --- | --- |
| `SessionStorageError` | File path, access permissions, key and saved session. Keep cookies and file contents out of logs. |
| `TransportError` | `reason`, `retry_after` and `session_refreshed`. A session refresh does not establish whether the previous operation completed. |
| `ConnectionFailure` | `reason` and `retryable`. Only `network` failures are marked as retryable. |
| `BotError` | The [bot’s](#bot) readiness, account and destination. |

Some calls return an error dict or `None`. Handle both exceptions and each function’s documented return values. See [error handling](#errors), [Facebook features](#features) and [group management](#threads).
