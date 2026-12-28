# Gửi tệp đính kèm

Với tin nhắn thường, tải tệp lên trước rồi chuyển ID và loại tệp cho [SendAPI](#send). Hai bước này có kết quả riêng. Với E2EE, truyền dữ liệu nhị phân trực tiếp cho [BridgeActions](#bridge-actions).

## Tải lên và kiểm tra ID {#attachments-upload}

Hàm sau nhận đường dẫn cục bộ do ứng dụng chọn và [dữ liệu phiên](#session). `_attachments` là module nội bộ của bản `v{{version}}`. `include_error=True` giúp phân biệt tệp bị từ chối với phản hồi không đọc được.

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

Trong coroutine, dùng kết quả vừa kiểm tra để gửi ảnh. Chuỗi rỗng bỏ phần chú thích. `SendAPI` cần cả `typeAttachment` lẫn `attachmentID`.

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

## Phân biệt hai trường loại tệp {#attachments-success-result-structure}

| Trường | Cách dùng |
| --- | --- |
| `attachmentID` | ID đính vào tin nhắn. `uploadID` chỉ định danh lần tải lên. |
| `typeAttachment` | Loại mà `SendAPI` nhận, gồm `image`, `gif`, `video`, `audio` hoặc `file`. |
| `attachmentType` | Thông tin máy chủ trả về, có thể là MIME như `image/jpeg`. |
| `attachmentUrl`, `videoDuration` | Dữ liệu bổ sung có thể trống. Giữ URL riêng tư. |

## Gửi nhiều tệp cùng loại {#attachments-uploading-multiple-files}

`_attachments.func` nhận cả danh sách đường dẫn nhưng bản `v{{version}}` chỉ đọc mục đầu tiên trong `metadata`. Để lấy đủ ID, gọi `upload_one` cho từng tệp. Ví dụ này dừng trước khi gửi nếu có tệp lỗi hoặc các tệp khác loại.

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

`send_album` trả về [kết quả gửi](#send-handling-responses). Nếu bước sau thất bại, các tệp đã tải lên trước đó vẫn có thể còn trên máy chủ.

## Chẩn đoán khi thiếu ID {#attachments-errors}

- `FileNotFoundError` xảy ra trước yêu cầu mạng khi đường dẫn không trỏ đến tệp. Danh sách rỗng gây `ValueError`. Chỉ cho phép tải lên tệp mà ứng dụng đã chọn hoặc phê duyệt.
- Với `include_error=False` mặc định, phản hồi thiếu metadata hợp lệ có thể trả về `None`. Khi bật tùy chọn này, kiểm tra `payload.get("error-code")` và `payload.get("file-rejected")` nếu có.
- Nếu gặp mã `1357054` hoặc `metadata` là `{"0": null}`, kiểm tra nội dung tệp, phần mở rộng, MIME và phiên đăng nhập. Đừng gửi khi chưa có ID hợp lệ.

> [!WARNING]
> `raw-excerpt` có thể chứa dữ liệu riêng tư. Chỉ ghi mã lỗi đã lọc và giai đoạn gặp lỗi vào log. Xem [hướng dẫn bảo mật](#security).
