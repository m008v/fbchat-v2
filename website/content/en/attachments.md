# Send attachments

For standard messages, upload the file first and pass its ID and type to [SendAPI](#send). Each step has its own result. For E2EE, pass bytes directly to [BridgeActions](#bridge-actions).

## Upload and validate the ID {#attachments-upload}

This helper takes a local path selected by your application and your [session data](#session). `_attachments` is an internal module in `v{{version}}`. Use `include_error=True` to distinguish a rejected file from an unreadable response.

```python
from fbchat_v2 import SendAPI
from fbchat_v2._messaging import _attachments


async def upload_one(path, data_fb):
    item = await _attachments.func(path, data_fb, include_error=True)
    if not item or item.get("error"):
        details = (item or {}).get("payload", {})
        if details.get("file-rejected"):
            raise RuntimeError("Upload rejected")
        raise RuntimeError("Upload unconfirmed")

    file_id = item.get("attachmentID")
    if isinstance(file_id, str) and file_id.strip():
        return item
    if type(file_id) is int and file_id > 0:
        return item
    raise RuntimeError("Missing attachment ID")
```

Inside a coroutine, use the validated upload to send an image. An empty string omits the caption. `SendAPI` requires both `typeAttachment` and `attachmentID`.

```python
photo = await upload_one("photo.jpg", data_fb)
result = await SendAPI().send(
    data_fb,
    "",
    threadID="100000000001",
    typeChat="user",
    typeAttachment=photo["typeAttachment"],
    attachmentID=photo["attachmentID"],
)
if result.get("success") != 1:
    raise RuntimeError("Message unconfirmed. Check the chat before retrying.")
```

## Tell the two type fields apart {#attachments-success-result-structure}

| Field | How to use it |
| --- | --- |
| `attachmentID` | ID to attach to the message. `uploadID` identifies the upload operation. |
| `typeAttachment` | Type accepted by `SendAPI`, one of `image`, `gif`, `video`, `audio` or `file`. |
| `attachmentType` | A server-provided hint, sometimes a MIME type such as `image/jpeg`. |
| `attachmentUrl`, `videoDuration` | Optional metadata. Keep URLs private. |

## Send multiple files of one type {#attachments-uploading-multiple-files}

`_attachments.func` accepts a list of paths, but `v{{version}}` reads only the first `metadata` entry. Call `upload_one` for each file to collect all IDs. This example stops before sending if an upload fails or the types differ.

```python
async def send_album(data_fb, thread_id, paths):
    if not paths:
        raise ValueError("Choose at least one image")
    ids = []
    for path in paths:
        item = await upload_one(path, data_fb)
        if item["typeAttachment"] != "image":
            raise ValueError("Expected an image")
        ids.append(item["attachmentID"])

    return await SendAPI().send(
        data_fb,
        "Trip photos",
        threadID=thread_id,
        typeChat="user",
        typeAttachment="image",
        attachmentID=ids,
    )
```

`send_album` returns the [send result](#send-handling-responses). Files uploaded before a later failure may remain on the server.

## Diagnose a missing ID {#attachments-errors}

- `FileNotFoundError` occurs before a network request if a path does not point to a file. An empty list raises `ValueError`. Only upload files selected or approved by your application.
- With the default `include_error=False`, a response without usable metadata can return `None`. Enable it to inspect `payload.get("error-code")` and `payload.get("file-rejected")` where available.
- If you see code `1357054` or `metadata` is `{"0": null}`, check the file contents, extension, MIME type and session. Wait for a valid ID before sending.

> [!WARNING]
> `raw-excerpt` can contain private data. Log only a filtered error code and the failing step. See [security guidance](#security).
