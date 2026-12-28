# Receive standard messages over MQTT

`listeningEvent` queues standard messages for your application to consume with `get_message()`. Use the [E2EE listener](#e2ee-listener) for encrypted chats or [MessengerBot](#bot) to register commands and event handlers.

## Consume messages and close the connection {#mqtt-consume}

`connect_mqtt()` runs until the listener stops. Start it in its own task and supply an async `handle` function to process messages in the selected conversation. The example skips the account’s own messages.

```python
import asyncio

from fbchat_v2 import ReconnectPolicy, listeningEvent


async def listen(data_fb, conversation_id, handle):
    owner_id = str(data_fb["FacebookID"])
    listener = listeningEvent(
        data_fb,
        message_queue_maxsize=1000,
        reconnect_policy=ReconnectPolicy(max_attempts=5),
    )
    task = asyncio.create_task(listener.connect_mqtt())
    try:
        while True:
            event = await listener.get_message(timeout=1)
            if event is None:
                if task.done() or listener.connection_state in {
                    "stopped",
                    "auth_required",
                    "fatal",
                }:
                    break
                continue
            if str(event["replyToID"]) != str(conversation_id):
                continue
            if not event["userID"] or str(event["userID"]) == owner_id:
                continue
            await handle(event)
    finally:
        await listener.disconnect()
        await task
```

`None` can mean a timeout or a stopped listener with a drained queue. Check the state before looping again to avoid a busy loop. Awaiting the task lets the caller see connection failures.

## Identify the sender and conversation {#mqtt-standardized-event-structure}

```json
{
  "type": "thread",
  "body": "ping",
  "timestamp": 1710000000000,
  "userID": "100000000001",
  "messageID": "mid.$example",
  "replyToID": "200000000001",
  "attachments": {"id": 0, "url": null}
}
```

- `userID` identifies the author. `replyToID` is the reply destination. In a group, use `replyToID` to avoid messaging the author privately.
- `type` is `"user"` or `"thread"`. For [SendAPI](#send), map `"thread"` to `typeChat=None`. Quoting the original message also requires `replyMessage=True` and a valid `messageID`.
- `body` may be `None`. `attachments` describes only the first file and its preview URL if available. Standard MQTT events have no guaranteed `mentions` field.

## Handle a full queue {#mqtt-queue}

When the local queue fills up, the listener drops the oldest item and increments `droppedMessages`. If the count rises, measure how long `handle` takes and move slow work to a bounded worker pool. Polling `bodyResults` can miss messages because it stores only the latest event.

Server code `100` signals an overflow in the remote sync queue. The listener makes a limited number of attempts to resync. In `v{{version}}`, a stale or malformed sequence number leaves the valid `lastSeqID` and `syncToken` pair intact. Valid messages in that packet can still enter the queue.

> [!TIP]
> The listener has a bounded in-memory duplicate filter. For actions that are hard to undo, persist processed `replyToID` and `messageID` pairs so a restart does not repeat the action.

## Reconnect and handle failures {#mqtt-reconnectpolicy-connectionfailure}

By default, `ReconnectPolicy` retries network failures with an initial one-second delay, doubling each time with 20% jitter and a 60-second cap. The counter resets after 60 stable seconds. `max_attempts=None` allows unlimited retries. The example allows five retries after the initial connection. Set it to `0` to disable retries.

Read `listener.connection_status` for `state`, `reason`, `attempt` and `next_retry_in` without logging message content. Catch `fbchat_v2.ConnectionFailure` at the call to `listen` and branch on `exc.reason`.

| `state` | Action |
| --- | --- |
| `starting`, `connected` | Wait for the connection or continue draining the queue. |
| `reconnecting` | Let the listener schedule the next attempt. Avoid a second reconnect loop. |
| `auth_required` | [Sign in again](#session) and create a new listener. Replace the old `AccountTransport` if used. |
| `fatal`, `stopped` | Drain available messages, await the task and check the reason before restarting. |
