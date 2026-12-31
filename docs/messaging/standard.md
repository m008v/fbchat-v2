# Gửi và nhận tin nhắn thường

[Bắt đầu](../getting-started/quickstart.md) · [Tin nhắn thường](standard.md) · [E2EE](e2ee.md) · [Facebook](../features/facebook-actions.md) · [Tra nhanh](../recipes/cheatsheet.md)

Trong trang này:

- [Gửi tin nhắn thường](#gửi-tin-nhắn-thường)
- [Upload và gửi attachment](#upload-và-gửi-attachment)
- [Listener MQTT thường](#listener-mqtt-thường)
- [Sửa, reaction và thu hồi tin thường](#sửa-reaction-và-thu-hồi-tin-thường)
- [Theme và Messenger Notes](#theme-và-messenger-notes)

Dùng các API dưới đây cho tin thường qua HTTP hoặc listener Python MQTT.
Với hội thoại mã hóa, xem [E2EE](e2ee.md). Tạo `data_fb` theo [quickstart](../getting-started/quickstart.md) trước khi gọi các ví dụ.

## Gửi tin nhắn thường

Khối đầu liệt kê tham số của `send()`. Để chạy thử, dùng ví dụ
[gửi tới một user](#gửi-tới-một-user) sau đó.

```python
await SendAPI().send(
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

### Gửi tới một user

```python
from fbchat_v2._messaging._send import api as SendAPI

result = await SendAPI().send(
    data_fb,
    "Xin chào",
    threadID="100012345678",
    typeChat="user",
)
```

### Gửi tới group thread

```python
result = await SendAPI().send(
    data_fb,
    "Thông báo nhóm",
    threadID="987654321",
    typeChat=None,
)
```

### Gửi tới nhiều user

```python
result = await SendAPI().send(
    data_fb,
    "Thông báo riêng",
    threadID=["10001", "10002"],
    typeChat="user",
)
```

Chỉ truyền danh sách người nhận khi dùng `typeChat="user"`.

### Reply message

```python
result = await SendAPI().send(
    data_fb,
    "Nội dung trả lời",
    threadID="100012345678",
    typeChat="user",
    replyMessage=True,
    messageID="mid.$original",
)
```

Nếu `replyMessage=True` mà thiếu `messageID`, API báo `ValueError` trước khi gửi request.

### Kiểm tra đầu vào

`send()` không nhận các đầu vào sau:

- `threadID` rỗng.
- `typeChat` khác `None` hoặc `"user"`.
- `typeAttachment` ngoài `gif`, `image`, `video`, `file`, `audio`.
- Chỉ truyền một trong hai `typeAttachment` và `attachmentID`.
- `attachmentID` là danh sách rỗng hoặc chứa ID không hợp lệ. Mỗi ID phải là
  số nguyên dương hoặc chuỗi có ít nhất một ký tự khác khoảng trắng.
- Cả nội dung lẫn tệp đính kèm đều rỗng.
- Danh sách người nhận rỗng hoặc chứa ID rỗng.

Mỗi lần gọi tạo form riêng nên có thể chạy đồng thời. `sender.results` chỉ giữ kết quả của lần gọi hoàn tất gần nhất; hãy dùng dict được hàm trả về để xử lý kết quả của từng lần gửi.

`send()` và `send_blocking()` chỉ báo thành công khi `payload.actions[0].message_id`
hợp lệ. Nếu phản hồi HTTP 200 có `error` hoặc `errors` báo lỗi, hoặc có
`success: false` ở cấp gốc hay trong `payload`, cả hai hàm trả về `error: 1`
kể cả khi có ID tin nhắn. Phản hồi JSON sai cấu trúc cũng trả về `error: 1`.


## Upload và gửi attachment

API:

```python
await _attachments.func(
    filenames,
    dataFB,
    client=None,
    include_error=False,
)
```

`filenames` nhận một đường dẫn hoặc danh sách đường dẫn. Module kiểm tra file tồn tại trước khi gửi request và luôn đóng file trong `finally`.

Parser hiện chỉ trả metadata của phần tử đầu tiên (`metadata[0]` hoặc `metadata["0"]`), không trả danh sách kết quả. Để gửi nhiều tệp và kiểm tra kết quả của từng tệp, hãy upload lần lượt, lấy từng `attachmentID` rồi truyền danh sách ID vào `_send`.

```python
from fbchat_v2._messaging import _attachments

uploaded = await _attachments.func(
    "photo.jpg",
    data_fb,
    include_error=True,
)
```

Kết quả thành công:

```python
{
    "attachmentID": "123...",
    "attachmentUrl": "https://...",
    "videoDuration": None,
    "attachmentType": "image/jpeg",
    "typeAttachment": "image",
}
```

`attachmentType` có thể là MIME hoặc loại tệp do Facebook trả về. Khi gọi `_send`, dùng `typeAttachment` đã chuẩn hóa:

```python
from fbchat_v2._messaging._send import api as SendAPI

if not uploaded or not uploaded.get("attachmentID"):
    raise RuntimeError(f"Upload không có attachment ID: {uploaded}")

result = await SendAPI().send(
    data_fb,
    "Ảnh của bạn đây",
    threadID="100012345678",
    typeChat="user",
    typeAttachment=uploaded["typeAttachment"],
    attachmentID=uploaded["attachmentID"],
)
```

Khi `include_error=False`, response không parse được trả `None`. Khi `include_error=True`, module trả error payload có `error-code`, `error-summary`, `error-description`, `metadata`, `file-rejected` và `raw-excerpt` đã giới hạn độ dài.

Nếu Facebook trả `metadata: {"0": null}` hoặc lỗi `1357054`, server đã từ chối upload hoặc endpoint/session không còn phù hợp. Không dùng kết quả đó làm attachment ID.


## Listener MQTT thường

Khởi tạo:

```python
from fbchat_v2._messaging._listening import listeningEvent

listener = listeningEvent(data_fb, message_queue_maxsize=1000)
```

Các method async:

| Method | Kết quả |
|---|---|
| `await get_last_seq_id()` | Lấy sequence ID ban đầu |
| `await connect_mqtt()` | Chạy MQTT loop đến khi disconnect |
| `await get_message(timeout=None)` | Lấy event tiếp theo hoặc `None` khi hết hạn hoặc listener đã dừng và hàng đợi rỗng |
| `await disconnect()` | Dừng client và worker loop |

Khi hủy `get_message()`, tin kế tiếp vẫn dành cho người đọc khác. Listener
đánh thức các lệnh đang chờ khi dừng hẳn. Sau khi đọc hết tin tồn, kiểm tra
`connection_state` để phân biệt dừng với hết thời gian chờ.

Listener chỉ đổi `syncToken` và đặt lại bộ đếm thử lại khi sequence đi kèm
hợp lệ và không nhỏ hơn giá trị đang lưu. Nếu sequence bị từ chối, lần kết nối
tiếp theo vẫn dùng cặp token và sequence hợp lệ trước đó.

Nếu MQTT báo tràn hàng đợi đồng bộ (`errorCode=100`), listener lấy lại
sequence một lần. Khi xác thực thất bại, nó dừng trước khi gửi yêu cầu
đồng bộ. Với `editMessage` và `changeTheme`, CONNACK 4 hoặc 5 cũng đặt
`AccountTransport` của tài khoản vào trạng thái cần xác thực lại. Các yêu
cầu HTTP và MQTT dùng chung transport đó sẽ bị chặn. Sau khi xác thực
lại, hãy tạo `AccountTransport` mới. Thay cookie trên cùng một transport
không xóa trạng thái `auth_required`.

Nhận event và dừng listener:

```python
import asyncio

listener_task = asyncio.create_task(listener.connect_mqtt())
try:
    while True:
        event = await listener.get_message(timeout=30)
        if event is None:
            if listener.connection_state in {"stopped", "auth_required", "fatal"}:
                break
            continue
        print(event["body"], event["messageID"])
finally:
    await listener.disconnect()
    await listener_task
```

Event đã chuẩn hóa:

```python
{
    "body": "...",
    "timestamp": 1710000000000,
    "userID": "1000...",
    "messageID": "mid.$...",
    "replyToID": "thread-id",
    "type": "thread",
    "attachments": {"id": 0, "url": None},
    "mentions": [],
}
```

Listener đọc toàn bộ delta trong payload và đưa event vào queue có giới hạn. Khi queue đầy, event cũ nhất bị bỏ và `droppedMessages` tăng. Theo dõi giá trị này để biết ứng dụng có xử lý tin chậm hơn tốc độ nhận hay không.

Bot mới nên đọc event từ queue, không kiểm tra lặp lại `bodyResults`. Thuộc tính này chỉ giữ kết quả gần nhất để tương thích code cũ; nhiều event đến liên tiếp có thể ghi đè nhau.


Xem [ReconnectPolicy và trạng thái kết nối](e2ee.md#tự-nối-lại) để đặt retry cho cả MQTT và E2EE.

## Sửa, reaction và thu hồi tin thường

```python
from fbchat_v2._messaging import _editMessage, _reactions, _unsend

edited = await _editMessage.func(
    data_fb,
    "mid.$message",
    "Nội dung mới",
)

reacted = await _reactions.func(
    data_fb,
    "ADD_REACTION",
    "mid.$message",
    "🔥",
)

removed = await _unsend.func("mid.$message", data_fb)
```

`_reactions.func()` chấp nhận `add`, `ADD_REACTION`, `remove` hoặc `REMOVE_REACTION`, không phân biệt hoa thường. ID và emoji không được rỗng.

`_editMessage` gửi LS task qua MQTT. Kết quả thành công chỉ xác nhận task đã được gửi lên `/ls_req`, chưa xác nhận server đã áp dụng thay đổi. Facebook thường chỉ cho sửa tin của chính tài khoản và có thể giới hạn thời gian sửa.


## Theme và Messenger Notes

`listThemes()` và `checkNote()` thử lại tối đa hai lần khi gặp lỗi tạm thời như
timeout, HTTP 502 hoặc 504. Nếu Facebook trả lỗi GraphQL kèm dữ liệu, cả hai
hàm đều trả lỗi. Danh sách theme rỗng và `has_notes=False` là kết quả hợp lệ.
Nếu thiếu danh sách hoặc `has_notes` không phải boolean, hãy xử lý `error=1`.

### Theme

```python
from fbchat_v2._messaging import _changeTheme

themes = await _changeTheme.listThemes(data_fb)
match = await _changeTheme.findTheme(data_fb, "love")
changed = await _changeTheme.changeTheme(
    data_fb,
    "thread-id",
    "love",
)
```

Entry point thống nhất:

```python
await _changeTheme.func(data_fb, action="list")
await _changeTheme.func(data_fb, themeName="love", action="find")
await _changeTheme.func(
    data_fb,
    threadID="thread-id",
    themeName="love",
    action="set",
)
```

Theme được match theo ID, tên chính xác rồi keyword. `changeTheme()` publish nhiều LS task cần thiết cho thread theme.

### Messenger Notes

```python
from fbchat_v2._messaging import _createNotes

current = await _createNotes.checkNote(data_fb)
created = await _createNotes.createNote(
    data_fb,
    "Đang viết bot",
    privacy="FRIENDS",
)
deleted = await _createNotes.deleteNote(data_fb, "note-id")
replaced = await _createNotes.recreateNote(
    data_fb,
    "old-note-id",
    "Nội dung mới",
)
```

Entry point:

```python
await _createNotes.func(data_fb, action="check")
await _createNotes.func(data_fb, action="create", text="Hello")
await _createNotes.func(data_fb, action="delete", noteID="note-id")
await _createNotes.func(
    data_fb,
    action="recreate",
    oldNoteID="old-id",
    newText="New note",
)
```

Từ bản nguồn `2.4.2`, `recreateNote()` kiểm tra cả `oldNoteID` và `newText`
trước khi xóa. Mỗi giá trị phải là chuỗi có ít nhất một ký tự khác khoảng trắng.
`createNote()` và `deleteNote()` gọi riêng áp dụng cùng quy tắc cho `text` và
`noteID`. Nội dung hợp lệ giữ nguyên khoảng trắng ở hai đầu.

Thư viện không tự gửi lại lệnh xóa hoặc tạo note. `recreateNote()` chỉ tạo
note mới khi Facebook xác nhận đã xóa note cũ. Nếu bước tạo trả lỗi,
kết quả có `error=1` và `deleted=True` ở cấp ngoài. Nếu bước tạo ném
`TransportError`, kiểm tra `getattr(exc, "deleted", False)` trên ngoại lệ.
Server không khôi phục note cũ. Hãy kiểm tra trạng thái trước khi gửi lại.
