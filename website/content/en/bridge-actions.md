# Interact and send media through the bridge

Once the [listener is ready](#e2ee-listener), use `listener.actions` to reuse its bridge process. Each `BridgeActions` object is bound to a particular process. If the watchdog replaces that process, read the property again before the next operation.

## Choose the operation for the chat {#bridge-actions-methods}

Use `await` with each method in the table. For standard messages, `thread_id` is a positive signed 64-bit integer. For E2EE, take `chat_jid` and `sender_jid` from the original event to identify the conversation and author.

| Action | Standard | E2EE |
| --- | --- | --- |
| React | `send_reaction(thread_id, message_id, emoji)` | `send_e2ee_reaction(chat_jid, message_id, sender_jid, emoji)` |
| Edit | `edit_message(message_id, new_text)` | `edit_e2ee_message(chat_jid, message_id, new_text)` |
| Unsend | `unsend_message(message_id)` | `unsend_e2ee_message(chat_jid, message_id)` |
| Typing | `send_typing_indicator(thread_id, is_typing, is_group=False, thread_type=1)` | `send_e2ee_typing(chat_jid, is_typing)` |

Check that you own the message before editing or unsending it. For standard chats, `await listener.actions.mark_read(thread_id, watermark_ts)` marks messages as read up to a timestamp in milliseconds. Passing `0` uses the current time and may include messages that just arrived.

## Read an image off the event loop and send it over E2EE {#bridge-actions-send-e2ee-images-without-blocking-event-loop}

This example reads a local JPEG approved by the application. The 8 MiB limit is an application choice to keep memory usage down. `BridgeActions` accepts nonempty data up to 100 MiB and handles base64 encoding for JSON-RPC.

```python
import asyncio
from pathlib import Path


def read_photo(path):
    limit = 8 * 1024 * 1024
    with Path(path).open("rb") as photo:
        data = photo.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("Choose a nonempty JPEG up to 8 MiB")
    return data


async def share_photo(listener, chat_jid):
    data = await asyncio.to_thread(read_photo, "photo.jpg")
    return await listener.actions.send_e2ee_image(
        chat_jid,
        data,
        mime_type="image/jpeg",
        caption="Trip photo",
    )
```

Pass the file’s raw `bytes`. When a filename is needed, provide only the name, up to 255 characters, with no path separators or control characters. Match the MIME type to the actual content.

| Content | Method |
| --- | --- |
| Standard image or file | `send_image(thread_id, data, filename)` or `send_file(thread_id, data, filename, mime_type)` |
| E2EE image or video | `send_e2ee_image(chat_jid, data)` or `send_e2ee_video(chat_jid, data)`, with optional `caption` |
| E2EE audio | `send_e2ee_audio(chat_jid, data, ptt=True)` for a voice note. Use `ptt=False` for regular audio. |
| E2EE document or sticker | `send_e2ee_document(chat_jid, data, filename, mime_type)` or `send_e2ee_sticker(chat_jid, data)` |

For standard images and files, check the [ACK status](#e2ee-listener-delivery-status) before using `messageId`. E2EE media results can differ. If the connection drops mid-send, check the chat before retrying to avoid duplicate attachments.

## Clear the typing indicator on failure {#bridge-actions-manage-cleanup-typing-state}

Supply an async `build_response` function that returns text. Put the cleanup in `finally` so it runs even if composing or sending fails. Handle cleanup errors separately to avoid resending an acknowledged reply.

```python
async def respond(listener, chat_jid, build_response):
    await listener.actions.send_e2ee_typing(chat_jid, True)
    try:
        text = await build_response()
        result = await listener.send_e2ee_message(chat_jid, text)
        if result.get("deliveryStatus") != "acknowledged":
            print("Reply unconfirmed. Check the chat.")
        return result
    finally:
        try:
            await listener.actions.send_e2ee_typing(chat_jid, False)
        except (RuntimeError, OSError) as exc:
            print("Typing cleanup failed", type(exc).__name__)
```

## Download media from an event {#bridge-actions-download}

In a [BotContext](#bot), `await ctx.download_attachment()` returns the first attachment as `bytes`. Pass a specific `BotAttachment` to select a different one. When using the bridge directly, choose the method that matches the incoming data.

- `await listener.actions.download_media(url)` returns `bytes` for a standard media URL. Use an HTTPS attachment URL from a verified source.
- `await listener.actions.download_e2ee_media(direct_path, media_key, media_sha256, media_enc_sha256, media_type, mime_type, file_size)` returns a dictionary. Check that `result["data"]` is `bytes` before using it. Map `file` to `document` and `voice` to `audio`.

> [!WARNING]
> Keep `mediaKey`, `directPath`, URLs and decrypted data private. When saving a file, choose your own name and directory. Do not use a sender-supplied path directly.
