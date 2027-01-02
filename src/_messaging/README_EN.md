# `_messaging` - Async messaging layer

> Send and receive messages, handle attachments and reactions, manage themes and notes, and use Messenger E2EE.

[![Tiếng Việt](https://img.shields.io/badge/Ti%E1%BA%BFng%20Vi%E1%BB%87t-0b8ecf?style=flat-square)](README.md)
[![DOCS](https://img.shields.io/badge/DOCS-2563eb?style=flat-square)](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md)
[![E2EE bridge](https://img.shields.io/badge/E2EE-bridge-ff6b35?style=flat-square)](../../bridge-e2ee/README.md)

## 📋 Contents

- [Responsibilities](#responsibilities)
- [Directory layout](#directory-layout)
- [Installation](#installation)
- [Public API](#public-api)
- [`dataFB` contract](#datafb-contract)
- [Regular sending](#regular-sending)
- [Attachment uploads](#attachment-uploads)
- [Regular MQTT listener](#regular-mqtt-listener)
- [E2EE listener](#e2ee-listener)
- [Bridge actions](#bridge-actions)
- [Standalone E2EE sender](#standalone-e2ee-sender)
- [Reactions, editing, and unsend](#reactions-editing-and-unsend)
- [Themes and Messenger Notes](#themes-and-messenger-notes)
- [Message requests](#message-requests)
- [Dependency map](#dependency-map)
- [Complete workflow](#complete-workflow)
- [Development rules](#development-rules)
- [Troubleshooting](#troubleshooting)

---

## 🎯 Responsibilities

`_messaging` provides these Messenger operations:

- Send text and attachments through regular HTTP endpoints.
- Receive regular realtime events through MQTT over WebSocket.
- Send and receive direct E2EE messages through the Go bridge.
- Edit, react to, unsend, and mark messages as read; send typing indicators.
- Send and download regular or encrypted media.
- Change themes and manage Messenger Notes.
- Fetch pending message requests.

The package receives `dataFB` from `_core`. The application is responsible for storing cookies and managing credentials.

---

## 🏗️ Directory layout

```text
src/fbchat_v2/_messaging/
├── __init__.py
├── _bot.py                   # MessengerBot and BotManager
├── _bot_events.py            # BotEvent, BotMessage, BotAttachment, and EventKind
├── _event_parser.py          # Convert bridge events to BotEvent
├── _bot_context.py           # BotContext and actions available to handlers
├── _router.py                # BotRouter, commands, middleware, and handler dispatch
├── _send.py                  # Regular text/attachment sending
├── _attachments.py           # File upload -> attachment ID
├── _listening.py             # MQTT connection, sync, and reconnect loop
├── _mqtt_payload.py          # Parse deltas and build sync requests
├── _mqtt_receive.py          # Shared queue for blocking and async readers
├── _listening_e2ee.py        # Backward-compatible E2EE listener facade
├── _bridge_redaction.py      # Log/secret redaction and event shape guard
├── _bridge_errors.py         # Protocol constants and bridge error classifier
├── _bridge_binary.py         # Binary discovery, SHA-256 check, and download
├── _bridge_pipes.py          # Drain stderr, join workers, and close pipes
├── _bridge_rpc.py            # Encode requests and match replies by ID and process
├── _bridge_startup.py        # Initialize the client and retry connection steps
├── _bridge_process.py        # Manage the child process, stdin, and stdout
├── _bridge_watchdog.py       # Health probe and generation respawn watchdog
├── _reconnect.py             # Retry policy and connection status
├── _bridge_actions.py        # Async JSON-RPC actions
├── _send_e2ee.py             # Standalone compatibility sender
├── _editMessage.py           # Edit through an LS task
├── _reactions.py             # Add/remove reaction
├── _unsend.py                # Regular HTTP unsend
├── _webhook_store.py         # Webhook reply store and outbound retry policy
├── _changeTheme.py           # Theme query and LS tasks
├── _createNotes.py           # 24-hour Messenger Notes
├── _message_requests.py      # Pending inbox
├── README.md
└── README_EN.md
```

`parse_bridge_event()` checks incoming bridge data and builds a `BotEvent`.
By default it skips messages when it identifies the bot as the sender.
`BotRouter` selects matching handlers and passes each one a `BotContext`.
Existing imports from `fbchat_v2` and `fbchat_v2._messaging._router` still work.

---

## ⚙️ Installation

Install the Python package:

```bash
python -m pip install -e .
```

Main dependencies:

| Package | Used for |
|---|---|
| `httpx` | Sending, uploads, reactions, unsend, and message requests |
| `paho-mqtt` | Regular listener and LS tasks |

### E2EE bridge

`bridge-e2ee/go.mod` requires Go 1.26.12.

```bash
git submodule update --init --recursive bridge-e2ee/meta
cd bridge-e2ee
go mod download
mkdir -p ../build
go build -ldflags="-s -w" -o ../build/fbchat-bridge-e2ee .
```

Use `..\build\fbchat-bridge-e2ee.exe` on Windows.

Python checks `binary_path=`, then `FBCHAT_E2EE_BIN`, a local build and finally
the release cache. Set `FBCHAT_E2EE_SHA256` to pin a custom build. The bridge
checks the pin at launch and on every restart. A managed cache always needs
a trusted digest. Missing digests and read failures leave the file in place.
A replacement must pass verification before it replaces the old file.

---

## 🌐 Public API

`src/fbchat_v2/_messaging/__init__.py`:

```python
__all__ = [
    "_attachments",
    "_changeTheme",
    "_createNotes",
    "_editMessage",
    "_listening",
    "_listening_e2ee",
    "_reactions",
    "_reconnect",
    "_send",
    "_send_e2ee",
    "_unsend",
    "_message_requests",
]
```

Import bridge actions directly:

```python
from fbchat_v2._messaging._bridge_actions import BridgeActions
```

Async API summary:

| Module | Main API |
|---|---|
| `_send.py` | `await api().send(...)` |
| `_attachments.py` | `await func(...)` |
| `_listening.py` | `await connect_mqtt()`, `get_message()`, `disconnect()` |
| `_listening_e2ee.py` | `await connect_mqtt()`, `send_message()`, `send_e2ee_message()` |
| `_bridge_actions.py` | Suffix-free async methods |
| `_editMessage.py` | `await editMessage(...)` or `func(...)` |
| `_reactions.py` | `await func(...)` |
| `_unsend.py` | `await func(...)` |
| `_changeTheme.py` | `await listThemes/findTheme/changeTheme/func` |
| `_createNotes.py` | `await checkNote/createNote/deleteNote/recreateNote/func` |
| `_message_requests.py` | `await func(...)` |

Blocking helpers have an explicit `_blocking` suffix. There are no redundant `func_async` or `func_sync` aliases.

### Receiving messages and recovering connections (2.4.2)

- If `when` raises, the bot reports the exception to `on_error` and checks
  the remaining routes. E2EE `messageEdit` events carry the chat JID in
  `threadId`, `isE2EE=true` and the editor's `senderJid`. This lets
  `ctx.reply()` reply to the original chat.
- Cancelling `get_message()` leaves the next event in the queue. Stopping
  the listener wakes pending readers. MQTT refreshes the sequence once per
  sync queue overflow. CONNACK 4/5 during an edit or theme change blocks
  HTTP and MQTT on the same `AccountTransport` until the session is updated.
- The bot checks its lease before writing a state change to the bridge.
  Writes already in progress can finish. Startup and recovery stop retrying
  if the bridge reports `permanent=true`, `retryable=false` or an unknown
  failure code.
- Webhook delivery acquires a slot before claiming the event and issuing
  its single-use reply token. A retry stops if the token has expired or
  was used. If a POST may have reached the receiver, retries keep the same
  delivery ID and token deadline. Deduplicate by `X-Fbchat-Delivery`.
- The MQTT sequence reader rejects a failed GraphQL batch. It can still
  use a valid sequence when an optional thread entry is malformed.

### Message receipts in `MessengerBot` (2.4.1)

- `@bot.on_read_receipt()` handles read receipts. Regular chats use `watermark_ts` and `receipt_type="read"`.
- For E2EE, `@bot.on_event("delivery_receipt")` handles delivery and `@bot.on_event("played_receipt")` handles media playback.
- The router examines at most the first 256 entries in `messageIds` and stops once `event.message_ids` contains 64 distinct valid IDs in bridge order. It rejects IDs containing ASCII control characters (including `DEL`), trims surrounding whitespace and removes duplicates. `event.message_id` holds the first valid ID.
- The bot ignores `sender`, `read-self` and `played-self` by default. Set `include_self_events=True` to receive them and check `event.receipt_type` to distinguish activity on your own devices.

---

## 📝 `dataFB` contract

Common fields:

```python
{
    "fb_dtsg": "...",
    "jazoest": "...",
    "sessionID": "...",
    "FacebookID": "1000...",
    "clientRevision": "...",
    "cookieFacebook": "c_user=...; xs=...; fr=...; datr=...;",
}
```

Create it with:

```python
from fbchat_v2._core._session import dataGetHome

data_fb = await dataGetHome(cookie)
if data_fb is None:
    raise RuntimeError("The Facebook session is invalid.")
```

The E2EE bridge requires `c_user`, `xs`, `datr`, and `fr`. Log only missing cookie names, never their values.

---

## 💬 Regular sending

### Signature

```python
await api().send(
    dataFB,
    contentSend,
    threadID,
    typeAttachment=None,
    attachmentID=None,
    typeChat=None,
    replyMessage=None,
    messageID=None,
    client=None,
)
```

| Parameter | Description |
|---|---|
| `contentSend` | Text, possibly empty when an attachment exists |
| `threadID` | User ID, group thread ID, or list of user IDs |
| `typeChat` | `"user"` for direct recipients, `None` for a group thread |
| `typeAttachment` | `gif`, `image`, `video`, `file`, or `audio` |
| `attachmentID` | One uploaded ID or a nonempty list of IDs. Each ID must be a positive integer or a nonblank string |
| `replyMessage` | Enable reply metadata |
| `messageID` | Original message, required for a reply |
| `client` | Optional reusable `httpx.AsyncClient` |

### Examples

```python
from fbchat_v2._messaging._send import api as SendAPI

sender = SendAPI()
direct = await sender.send(
    data_fb,
    "Hello",
    threadID="100012345678",
    typeChat="user",
)

group = await sender.send(
    data_fb,
    "Group announcement",
    threadID="group-thread-id",
    typeChat=None,
)

multiple = await sender.send(
    data_fb,
    "Private announcement",
    threadID=["10001", "10002"],
    typeChat="user",
)

reply = await sender.send(
    data_fb,
    "Reply text",
    threadID="100012345678",
    typeChat="user",
    replyMessage=True,
    messageID="mid.$original",
)
```

Success:

```python
{
    "success": 1,
    "payload": {
        "messageID": "mid.$...",
        "timestamp": 1710000000000,
    },
}
```

Server or parser error:

```python
{
    "error": 1,
    "payload": {
        "error-description": "...",
        "error-code": 123,
    },
}
```

`send()` and `send_blocking()` require a valid `payload.actions[0].message_id`.
An explicit failure at the root or in `payload`, including `success: false`,
returns `error: 1` even if an ID is present. Malformed JSON responses also
return `error: 1`.

Invalid input raises `ValueError` before a request. Each call builds its own form, so concurrent calls can share a sender. `sender.results` holds only the result of the most recently completed call; use the returned dictionary to handle each request.

---

## 📎 Attachment uploads

```python
await _attachments.func(
    filenames,
    dataFB,
    client=None,
    include_error=False,
)
```

`filenames` accepts a string or list of strings. An empty list raises `ValueError`; a missing path raises `FileNotFoundError`.

The parser currently returns metadata for only the first file. To send several files, upload each one separately, check each `attachmentID`, and pass the collected IDs to the sender. Passing a list of paths to the upload function does not make the result a list.

```python
from fbchat_v2._messaging import _attachments

uploaded = await _attachments.func(
    "photo.jpg",
    data_fb,
    include_error=True,
)
```

Success:

```python
{
    "attachmentID": "123...",
    "attachmentUrl": "https://...",
    "videoDuration": None,
    "attachmentType": "image/jpeg",
    "typeAttachment": "image",
}
```

Use normalized `typeAttachment` when sending, not the MIME-like `attachmentType`:

```python
if not uploaded or not uploaded.get("attachmentID"):
    raise RuntimeError(f"Upload failed: {uploaded}")

result = await sender.send(
    data_fb,
    "Attached image",
    threadID="100012345678",
    typeChat="user",
    typeAttachment=uploaded["typeAttachment"],
    attachmentID=uploaded["attachmentID"],
)
```

With `include_error=True`, diagnostics include error code, summary, description, upload ID, metadata, file rejection state, and a bounded raw excerpt. An `uploadID` is not an `attachmentID`, and `metadata["0"] is None` is not success.

File handles are closed in `finally`. If no async client is supplied, the legacy upload runs on a worker thread. With `httpx.AsyncClient`, the multipart request runs directly as async code.

---

## 📡 Regular MQTT listener

```python
from fbchat_v2._messaging._listening import listeningEvent

listener = listeningEvent(data_fb, message_queue_maxsize=1000)
```

Lifecycle:

```python
import asyncio

task = asyncio.create_task(listener.connect_mqtt())
try:
    while True:
        event = await listener.get_message(timeout=30)
        if event is None:
            if listener.connection_state in {"stopped", "auth_required", "fatal"}:
                break
            continue
        print(event)
finally:
    await listener.disconnect()
    await task
```

| Method | Description |
|---|---|
| `get_last_seq_id()` | Asynchronously fetch the initial sequence ID |
| `connect_mqtt()` | Move the blocking `paho-mqtt` loop to a worker thread |
| `get_message(timeout=None)` | Consume the next event or return `None` |
| `disconnect()` | Stop the client and reconnect loop |

Receive timeouts must be finite, non-negative seconds. Use `None` to wait
indefinitely or `0` to poll the queue immediately. Negative values, `NaN` and
infinities raise `ValueError` before a message can be consumed.

While MQTT fetches a sequence to create the queue, calls to `get_last_seq_id()`
and `get_last_seq_id_blocking()` from other threads return the last known value
or `None` if unavailable. Late responses from older lookups cannot overwrite it.

MQTT replaces `syncToken` and resets the retry count only when the accompanying
sequence is valid and at least as recent as the stored value. The listener
still delivers valid messages in a packet with a stale or malformed sequence.

During reconnect, the listener ignores late callbacks from the old client.
If you call `disconnect()` while the listener is decoding a message, it
discards that message and leaves the sync position unchanged. You can still
read messages that were already in the queue.

Normalized event:

```python
{
    "body": "ping",
    "timestamp": 1710000000000,
    "userID": "1000...",
    "messageID": "mid.$...",
    "replyToID": "thread-id",
    "type": "thread",
    "attachments": {"id": 0, "url": None},
    "mentions": [],
}
```

The listener parses all deltas, verifies TLS, and uses a bounded queue. It drops the oldest event and increments `droppedMessages` only if the queue is still full when it inserts the new event.

When the listener stops, pending `get_message()` and `get_message_blocking(block=True)` calls return `None`, even if the listener restarts immediately. New calls can still drain queued messages. Messages that arrive after the timeout remain available for the next call.

`bodyResults` is a snapshot kept for compatibility. New bots should read the queue through `get_message()` so that consecutive events are not overwritten. An outer loop controls reconnect; do not call `connect_mqtt()` recursively from an MQTT callback, as this can create extra clients and grow the stack.

---

## 🔐 E2EE listener

```python
from fbchat_v2._messaging._listening_e2ee import listeningE2EEEvent

listener = listeningE2EEEvent(
    data_fb,
    log_level="none",
    device_path=None,
    e2ee_memory_only=True,
    enable_e2ee=True,
    binary_path=None,
)
```

| Method | Kind | Description |
|---|---|---|
| `on_message(fn)` | Sync registration | Register a raw event callback |
| `wait_until_connected(...)` | Blocking wait | Wait for handshake through `to_thread` |
| `connect_mqtt()` | Async | Launch, connect, and poll the bridge |
| `send_message(...)` | Async | Send a regular message through the bridge |
| `send_e2ee_message(...)` | Async | Send encrypted text |
| `stop()` | Sync signal | Stop the listener and bridge |

### Thread-safe callback handoff

Bridge callbacks do not run on the asyncio event loop:

```python
import asyncio

loop = asyncio.get_running_loop()
events: asyncio.Queue[dict] = asyncio.Queue(maxsize=1000)


def enqueue(event: dict) -> None:
    if events.full():
        events.get_nowait()
    events.put_nowait(event)


listener.on_message(lambda event: loop.call_soon_threadsafe(enqueue, event))
task = asyncio.create_task(listener.connect_mqtt())
```

Do not pass `listener.connect_mqtt` to `threading.Thread`; it is a coroutine and will never be awaited.

### Wait for readiness

```python
ready = await asyncio.to_thread(
    listener.wait_until_connected,
    listener.startup_timeout,
    require_e2ee=True,
)
if not ready:
    raise TimeoutError("The E2EE listener is not ready.")
```

`startup_timeout` is an overall limit longer than the combined timeouts of the
individual startup steps. With E2EE enabled, `require_e2ee=True` waits for
both channels to be ready at the same time. Calling `stop()` wakes all pending
`wait_until_connected()` calls so they can return `False` during startup or
reconnection. On failure, the wrapper keeps the original exception
chain and identifies the failed step, so the outer timeout does not hide the cause.

### Raw event

```python
{
    "type": "e2eeMessage",
    "data": {
        "id": "...",
        "text": "ping",
        "timestampMs": 1710000000000,
        "senderId": "1000...",
        "threadId": "...",
        "chatJid": "1000...@msgr",
        "senderJid": "1000...@msgr",
        "attachments": [],
        "mentions": [],
    },
}
```

Common event types include `ready`, `e2eeConnected`, `message`, `e2eeMessage`, `reconnected`, `disconnected`, `error`, and `bridge_fatal`.

### Send and reply

```python
result = await listener.send_e2ee_message(
    "100012345678@msgr",
    "Encrypted hello",
)

data = event["data"]
reply = await listener.send_e2ee_message(
    data["chatJid"],
    "pong",
    reply_to_id=data["id"],
    reply_to_sender_jid=data["senderJid"],
)
```

### Shutdown

```python
try:
    ...
finally:
    listener.stop()
    await task
```

Since 2.3.5, E2EE shares `ReconnectPolicy` with MQTT: network failures use
capped backoff and jitter, with unlimited retries by default. Authentication,
protocol, and configuration failures stop retrying. A healthy Go process owns
socket reconnection. With `e2ee_memory_only=True`, a process crash reports
`device_state_lost` instead of pairing a new device; use `e2ee_memory_only=False`
and a dedicated `device_path` to retain state across processes.
Monitor `connection_status`, the listener task, and `bridge_fatal`; see
[DOCS](https://github.com/m008v/fbchat-v2/blob/main/docs/messaging/e2ee.md#tự-nối-lại) for configuration.

Each RPC reply must match both the request ID and the bridge process that
received the request. If the child process or its writer stops while Python
is preparing a request, the call fails before it can enter the old queue.
When the watchdog replaces the process, it restores the connection without
resending messages that were waiting for acknowledgment.

---

## 🌉 Bridge actions

```python
from fbchat_v2._messaging._bridge_actions import BridgeActions

if listener._bridge is None:
    raise RuntimeError("The bridge is not ready.")
actions = BridgeActions(listener._bridge)
```

### Message and presence actions

```python
await actions.edit_message("mid.$...", "New text")
await actions.unsend_message("mid.$...")

await actions.edit_e2ee_message(
    "100012345678@msgr",
    "message-id",
    "New encrypted text",
)
await actions.unsend_e2ee_message(
    "100012345678@msgr",
    "message-id",
)

await actions.send_typing_indicator(123456789, True)
await actions.mark_read(123456789, 1710000000000)
await actions.send_e2ee_typing("100012345678@msgr", True)
```

### Encrypted image and audio

```python
from pathlib import Path
import asyncio

image = await asyncio.to_thread(Path("photo.jpg").read_bytes)
await actions.send_e2ee_image(
    "100012345678@msgr",
    image,
    mime_type="image/jpeg",
    caption="Test image",
)

audio = await asyncio.to_thread(Path("voice.ogg").read_bytes)
await actions.send_e2ee_audio(
    "100012345678@msgr",
    audio,
    mime_type="audio/ogg; codecs=opus",
    duration=3200,
    ptt=True,
)
```

Binary data is base64-encoded for JSON-RPC. `_BridgeProcess` limits each request to 150 MiB. Base64 adds roughly one third to the size, so the source file must be well below that limit.

### Media download

```python
content: bytes = await actions.download_media(url)

result = await actions.download_e2ee_media(
    direct_path=attachment["directPath"],
    media_key=attachment["mediaKey"],
    media_sha256=attachment["mediaSha256"],
    media_enc_sha256=attachment["mediaEncSha256"],
    media_type=attachment["mediaType"],
    mime_type=attachment["mimeType"],
    file_size=int(attachment["fileSize"]),
)
content = result["data"]
```

The wrapper decodes base64 into bytes and preserves other metadata.

---

## 🔐 Standalone E2EE sender

`E2EESendAPI` (`_send_e2ee.api`) supports both `send()` and `await asend()`. It can reuse a listener bridge or launch its own. For concurrent sends, use the result returned by each call. `sender.results` is shared debug state.

```python
from fbchat_v2._messaging._send_e2ee import api as E2EESender

sender = E2EESender(listener=listener)
result = await sender.asend("100012345678", "Hello")
```

For a standalone sender, use `async with` or `await sender.aconnect()`.
The handshake checks the bridge version, capabilities and readiness of
each requested channel. Cancelling startup closes only that attempt's
bridge and waits for its worker before propagating cancellation.
After `aconnect(enable_e2ee=False)`, close the sender before reconnecting with E2EE enabled.

```python
async with E2EESender(dataFB=data_fb) as sender:
    result = await sender.asend_to_user("100012345678", "Hello")
```

New async applications should use `listener.send_e2ee_message()` directly. A standalone sender has its own pairing state and subprocess, so avoid creating one for every send.

`normalize_chat_jid()` converts a numeric Facebook ID to `<id>@msgr`, preserves a full JID, and rejects arbitrary non-ID text.

---

## 🔄 Reactions, editing, and unsend

### Reactions

```python
from fbchat_v2._messaging import _reactions

response = await _reactions.func(
    data_fb,
    "add",
    "mid.$message",
    "🔥",
    client=client,
)
payload = response.json()
```

`typeAdded` accepts case-insensitive `add`, `ADD_REACTION`, `remove`, and `REMOVE_REACTION`. The function returns a raw `httpx.Response` after `raise_for_status()`; callers must still inspect GraphQL errors in JSON.

### Edit through an LS task

```python
from fbchat_v2._messaging import _editMessage

result = await _editMessage.func(
    data_fb,
    "mid.$message",
    "New text",
    timeout=20,
)
```

`editMessage()` and `func()` are both async. Success confirms that the LS task was published, not that the server applied the edit. The server can still reject an old message or one not owned by the account.

### HTTP unsend

```python
from fbchat_v2._messaging import _unsend

result = await _unsend.func(
    "mid.$message",
    data_fb,
    client=client,
)
```

An empty ID raises `ValueError`. Invalid JSON or a Facebook error becomes an error dictionary.

---

## 🎨 Themes and Messenger Notes

`listThemes` and `checkNote` retry at most twice for transient network failures and selected HTTP errors such as 502 and 504. Both return an error if Facebook reports a GraphQL error alongside partial data.

### Themes

```python
from fbchat_v2._messaging import _changeTheme

themes = await _changeTheme.listThemes(data_fb)
match = await _changeTheme.findTheme(data_fb, "love")
changed = await _changeTheme.changeTheme(data_fb, "thread-id", "love")

await _changeTheme.func(data_fb, action="list")
await _changeTheme.func(data_fb, themeName="love", action="find")
await _changeTheme.func(
    data_fb,
    threadID="thread-id",
    themeName="love",
    action="set",
)
```

`listThemes` accepts an empty list. If Facebook omits `messenger_thread_themes` or sends the wrong type, the function returns `error=1`.

`findTheme` matches by ID, exact name, and then keyword. `changeTheme` publishes the required LS tasks. Facebook can still reject the change after publication.

### Notes

```python
from fbchat_v2._messaging import _createNotes

current = await _createNotes.checkNote(data_fb)
created = await _createNotes.createNote(
    data_fb,
    "Coding fbchat-v2",
    privacy="FRIENDS",
)
deleted = await _createNotes.deleteNote(data_fb, "note-id")
replaced = await _createNotes.recreateNote(
    data_fb,
    "old-note-id",
    "New note",
)
```

The `func` entry point supports `check`, `create`, `delete`, and `recreate`. Empty text or note IDs produce an error. The module sets a default lifetime of 24 hours for notes.

`checkNote` returns `data["has_notes"]` only when Facebook supplies a boolean. If the field is missing or has the wrong type, handle `error=1` before deciding whether to create a note.

`createNote` and `deleteNote` require the text and ID to be strings containing at least one non-whitespace character. The library never retries either operation automatically, even after a timeout.

`recreateNote` checks both values before deleting anything and waits for Facebook to confirm deletion before creating the new note. If creation fails, the error result or `TransportError` carries `deleted=True`. The server cannot roll back the deletion.

---

## 📬 Message requests

```python
from fbchat_v2._messaging import _message_requests

result = await _message_requests.func(data_fb, client=client)
if result.get("success"):
    pending = result["data"]
    print(pending["total_count"])
```

```python
{
    "success": 1,
    "messages": "Lấy danh sách message requests thành công.",
    "data": {
        0: {
            "senderID": "...",
            "snippet": "...",
            "timestamp_precise": "...",
        },
        "total_count": 1,
    },
}
```

The parser handles a GraphQL batch containing consecutive JSON objects and finds `o0`. Invalid or error responses produce an error dictionary.

---

## 🔗 Dependency map

```mermaid
flowchart TD
    A[dataFB] --> B[_send / attachments / actions]
    A --> C[_listening]
    A --> D[_listening_e2ee]

    B --> E[_core HTTP helpers]
    E --> F[httpx.AsyncClient]

    C --> G[paho-mqtt worker]
    G --> H[MQTT queue]
    H --> I[asyncio consumer]

    D --> J[_BridgeProcess]
    J <--> K[Go bridge]
    K <--> L[Messenger E2EE]
    J --> M[BridgeActions]
```

---

## 🛤️ Complete workflow

```python
import asyncio

from fbchat_v2._messaging._listening_e2ee import listeningE2EEEvent


async def run(data_fb: dict) -> None:
    listener = listeningE2EEEvent(data_fb)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=1000)

    def enqueue(event: dict) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)

    listener.on_message(lambda event: loop.call_soon_threadsafe(enqueue, event))
    listener_task = asyncio.create_task(listener.connect_mqtt())

    try:
        ready = await asyncio.to_thread(
            listener.wait_until_connected,
            listener.startup_timeout,
            require_e2ee=True,
        )
        if not ready:
            raise TimeoutError("The bridge is not ready.")

        while True:
            if listener_task.done():
                listener_task.result()
            event = await queue.get()
            if event.get("type") != "e2eeMessage":
                continue
            data = event.get("data") or {}
            if data.get("text") != "/ping":
                continue
            await listener.send_e2ee_message(
                data["chatJid"],
                "pong",
                reply_to_id=data["id"],
                reply_to_sender_jid=data["senderJid"],
            )
    finally:
        listener.stop()
        await listener_task
```

For a real application, add message ID deduplication, self-message filtering, structured logs, queue overflow handling, cancellation, and listener task metrics.

---

## 📏 Development rules

- New public I/O APIs are async and have no `_async` suffix.
- Blocking helpers use `_blocking` and stay behind explicit boundaries.
- Async HTTP uses `httpx.AsyncClient` and optional `client=` injection.
- Never mutate a form shared by concurrent coroutines.
- Listener callbacks hand events to the loop through a thread-safe queue.
- Queues require a finite size and an explicit overflow policy.
- Stop or disconnect, then await the listener task during shutdown.
- Validate IDs, enums, files, and attachment metadata before the next request.
- LS task publication is not server-confirmed mutation.
- Never log cookies, `dataFB`, E2EE device state, or media keys.
- A new bridge RPC requires Go dispatch, Python wrapper, tests, and documentation together.

---

## 🩺 Troubleshooting

| Symptom | Common cause | Fix |
|---|---|---|
| `connect_mqtt was never awaited` | A coroutine was passed to `threading.Thread` | Use `create_task` and `await` |
| `'coroutine' object has no attribute 'get'` | Async bridge call used like sync code | Await `call()` or use internal `call_blocking()` |
| Listener receives nothing | Late callback, handshake race, or dead task | Register first, wait for readiness, monitor task |
| Events disappear during bursts | `bodyResults` snapshot was polled | Consume `get_message()` or an application queue |
| Queue drops events | Consumer is too slow | Optimize handlers, set a controlled limit, monitor metrics |
| Upload returns `None` | No valid metadata in response | Enable `include_error`, inspect session/file/endpoint |
| Upload has `uploadID` only | Server rejected or did not finalize the file | Never use it as `attachmentID` |
| Invalid attachment type | MIME was passed to send | Use `uploaded["typeAttachment"]` |
| E2EE send races connection | Send called before handshake | Wait with `require_e2ee=True` |
| Missing bridge binary | Submodule/build missing or bad override | Build with the declared Go version and check path |
| Bridge keeps respawning | Cookie, binary, or version failure | Read stderr and monitor `bridge_fatal` |
| Edit/theme reports success but UI does not change | Only the LS task was published | Verify the later event or UI state |
| Reaction HTTP 200 but no change | GraphQL body contains an error | Parse JSON and inspect `errors` |

If the listener is not running, check its task, handshake, and callbacks before creating another instance. Extra threads can duplicate bridge processes and pairing state without fixing the original failure.
