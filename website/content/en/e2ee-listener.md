# Receive and reply to E2EE messages

After [installing the bridge](#e2ee-setup), use `listeningE2EEEvent` to receive standard and E2EE events in one process. Register the callback before connecting and wait for both channels to be ready before sending.

## Hand events back to asyncio {#e2ee-listener-start}

`on_message` takes a synchronous function that runs on the bridge’s event reader thread. Use `loop.call_soon_threadsafe` to access `asyncio.Queue` on the event loop. This example accepts only `/ping` from other people in the selected chat.

```python
import asyncio
from contextlib import suppress

from fbchat_v2 import ReconnectPolicy, listeningE2EEEvent


async def run_e2ee(data_fb, chat_jid, handle):
    owner_id = str(data_fb["FacebookID"])
    listener = listeningE2EEEvent(
        data_fb,
        enable_e2ee=True,
        reconnect_policy=ReconnectPolicy(max_attempts=5),
    )
    loop = asyncio.get_running_loop()
    inbox = asyncio.Queue(maxsize=100)

    def enqueue(data):
        if inbox.full():
            print("E2EE queue full. Dropped one command.")
            return
        inbox.put_nowait(data)

    @listener.on_message
    def receive(event):
        data = event.get("data")
        if event.get("type") != "e2eeMessage" or not isinstance(data, dict):
            return
        if data.get("chatJid") != chat_jid or data.get("text") != "/ping":
            return
        if not data.get("senderId") or str(data["senderId"]) == owner_id:
            return
        if data.get("id") and data.get("senderJid"):
            loop.call_soon_threadsafe(enqueue, data)

    task = asyncio.create_task(listener.connect_mqtt())
    try:
        ready = await asyncio.to_thread(
            listener.wait_until_connected,
            listener.startup_timeout,
            require_e2ee=True,
        )
        if not ready:
            raise RuntimeError("E2EE listener not ready")
        while not task.done():
            try:
                data = await asyncio.wait_for(inbox.get(), timeout=1)
            except asyncio.TimeoutError:
                continue
            await handle(listener, data)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
```

If the queue fills up, this example drops the incoming command and reports overload. `wait_until_connected` returns `False` on timeout or shutdown and re-raises any startup error. This example stops after one wait. Applications can wait again on the same listener while its state is `reconnecting`.

## Recognize bridge events {#e2ee-listener-important-event-types}

| `event["type"]` | Meaning |
| --- | --- |
| `ready`, `e2eeConnected` | Standard and encrypted channels report separately. Receiving `ready` alone is insufficient for an E2EE send. |
| `message`, `e2eeMessage` | Standard messages use `threadId`. Decrypted E2EE messages use `chatJid`. |
| `reaction`, `e2eeReaction`, `messageEdit`, `messageUnsend` | Actions on existing messages. See [BotRouter](#bot) for decorator-based handling. |
| `typing`, `readReceipt`, `e2eeReceipt` | Typing indicators and conversation receipts. |
| `error`, `bridge_fatal`, `potential_message_gap` | Inspect `listener.connection_status`. Alert on terminal failures or a possible gap in messages. |

## Read an e2eeMessage event {#e2ee-listener-e2eemessage-structure}

This abbreviated example uses a direct chat JID. `attachments`, `mentions` and `replyTo` may be absent. Keep full events out of logs because `data` contains decrypted content.

```json
{
  "type": "e2eeMessage",
  "data": {
    "id": "example-message",
    "threadId": 100000000001,
    "chatJid": "100000000001@msgr",
    "senderId": 100000000001,
    "senderJid": "100000000001@msgr",
    "text": "/ping",
    "timestampMs": 1710000000000
  }
}
```

## Reply to the original message {#e2ee-listener-sending-replying-e2ee-messages}

Use `chatJid` as the destination and preserve the original `id` and `senderJid` pair. Omit both `reply_to_` arguments for a new message. On the same bridge’s standard channel, call `await listener.send_message(thread_id, text, reply_to_id=message_id)` with an integer `thread_id`.

```python
async def reply_ping(listener, data):
    result = await listener.send_e2ee_message(
        data["chatJid"],
        "pong",
        reply_to_id=data["id"],
        reply_to_sender_jid=data["senderJid"],
    )
    if result.get("deliveryStatus") != "acknowledged":
        print("Reply unconfirmed. Check the chat before retrying.")
        return
    print("Reply acknowledged")
```

Run this in a coroutine with `data_fb` from your [session](#session) and replace the sample JID with your test chat’s JID.

```python
await run_e2ee(data_fb, "100000000001@msgr", reply_ping)
```

## Distinguish an ACK from an uncertain result {#e2ee-listener-delivery-status}

Check `deliveryStatus` for E2EE text and for standard text, image and file sends through the bridge. An ACK confirms that the bridge received a send acknowledgement. Read receipts are separate events.

| Result | Action |
| --- | --- |
| `acknowledged` | Use `messageId` to reference the message. Standard sends require an ACK matching the temporary ID and a server-issued ID. |
| `unknown` | The message may have arrived. E2EE can still include a client-generated `messageId`. Check the conversation before deciding whether to resend. |
| Exception | Distinguish invalid input, connection failures and server rejection. If the request may have left the client, keep the outcome unconfirmed. |

For send-only use, open a standalone `E2EESendAPI` inside a coroutine. This wrapper puts `deliveryStatus` in `payload` and returns `uncertain=1` with `payload.retryable=False` for `unknown`. With an active listener, reuse its connection through `E2EESendAPI(listener=listener)`.

```python
from fbchat_v2 import E2EESendAPI

async with E2EESendAPI(dataFB=data_fb) as sender:
    result = await sender.asend("100000000001@msgr", "Hello!")
    payload = result.get("payload", {})
    if result.get("uncertain"):
        print("Unconfirmed. Do not resend automatically.")
    elif result.get("success") and payload.get("deliveryStatus") == "acknowledged":
        message_id = payload.get("messageID")
    else:
        print("Check the connection and send result.")
```

## Recover and stop the listener {#e2ee-listener-recovery}

Go reconnects interrupted sockets. Python uses [ReconnectPolicy](#mqtt-reconnectpolicy-connectionfailure) for startup, recovery checks and process replacement when the bridge fails. An `auth_required` state requires a [fresh sign-in](#session). Reconnecting does not resolve sends with an `unknown` status.

- By default, `e2ee_memory_only=True` keeps the device in RAM. If the process dies and loses that state, the listener reports `device_state_lost` and stops without pairing a new device.
- For persistence across restarts, set `e2ee_memory_only=False` and `device_path=".state/e2ee_device.json"`. Use a separate file per account and [protect it](#security) like a credential.
- `stop()` wakes pending waiters. Cancelling and awaiting the task as shown above lets the worker close the bridge. Each instance is single-use. Wait for the old task to finish before creating a new listener.
