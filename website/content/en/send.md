# Send and reply to standard messages

Use `SendAPI` with a [signed-in session](#session) and a user or group ID. For end-to-end encrypted chats, send through the [E2EE listener](#e2ee-listener) using the chat JID.

## Choose the recipient {#send-recipient}

Run the setup and one of the examples in the same coroutine. `data_fb` holds the sender’s session data. Replace the sample IDs with IDs from a test conversation you have permission to use.

```python
from fbchat_v2 import SendAPI

sender = SendAPI()
```

<!-- tab:send-user | One person -->

Pass the user ID with `typeChat="user"`.

```python
result = await sender.send(
    data_fb,
    "Hello!",
    threadID="100000000001",
    typeChat="user",
)
```

<!-- tab:send-group | Group -->

For an existing group, pass its thread ID and leave `typeChat=None` at its default. The value `"group"` raises `ValueError`.

```python
result = await sender.send(data_fb, "Hello team!", threadID="200000000001")
```

<!-- tab:send-many | Multiple people -->

With `typeChat="user"`, a list of IDs goes into **one request**. If each person needs a private message, send to one recipient at a time and track each result separately.

```python
result = await sender.send(
    data_fb,
    "Can we meet at 10?",
    threadID=["100000000001", "100000000002"],
    typeChat="user",
)
```

<!-- tab:send-reply | Reply -->

`threadID` selects the conversation. `messageID` identifies the original message in that conversation. Omit `typeChat="user"` when replying in a group.

```python
result = await sender.send(
    data_fb,
    "Yes, 10 works.",
    threadID="100000000001",
    typeChat="user",
    replyMessage=True,
    messageID="mid.$original",
)
```

<!-- /tabs -->

IDs must be nonblank. `contentSend` accepts a string or an integer. Use an empty string only with an [attachment](#attachments).

## Check each send result {#send-handling-responses}

HTTP 200 only tells you the server responded. Version `v{{version}}` checks for errors at the top level and inside `payload` and requires a valid `payload.actions[0].message_id`. For concurrent sends, use the return value of each call. Another call may already have overwritten `sender.results`.

```python
if result.get("success") == 1:
    message_id = result["payload"]["messageID"]
    timestamp = result["payload"].get("timestamp")
else:
    error_code = result.get("payload", {}).get("error-code")
    print("Send unconfirmed", error_code if isinstance(error_code, int) else None)
```

| Signal | What to do |
| --- | --- |
| `ValueError` | Fix the ID, chat type or reply parameters before trying again. |
| `httpx.HTTPStatusError` | Check the HTTP status. Sign in again if the session expired. |
| `httpx.RequestError`, `error=1` | Check the conversation before resending. A lost connection, malformed JSON or missing ID can leave the outcome unclear. |

Pass `client=` to [reuse HTTPX connections](#httpx). For synchronous programs, use `send_blocking` and `httpx.Client`. Your application closes any client it creates.

## Work with existing messages {#send-message-actions}

If a bridge is running, use [BridgeActions](#bridge-actions). The direct helpers in `v{{version}}` have different return types. Modules prefixed with `_` are internal, so check their contracts when upgrading.

```python
from fbchat_v2 import editMessage
from fbchat_v2._messaging import _message_requests, _reactions, _unsend
```

| Call inside a coroutine | What to check |
| --- | --- |
| `await _reactions.func(data_fb, "add", message_id, "👍")` | Returns an `httpx.Response`. Check the body for GraphQL errors. Use `"remove"` with the emoji to remove it. |
| `await editMessage.func(data_fb, message_id, "Updated")` | `success=1` confirms publication of the edit task over MQTT. Verify the change in the conversation. |
| `await _unsend.func(message_id, data_fb)` | Confirm the ID belongs to your own message before unsending. Check `success` or `error`. |
| `await _message_requests.func(data_fb)` | On success, `result["data"]["total_count"]` gives the request count. Entries use integer keys starting at `0` in `result["data"]`. |
