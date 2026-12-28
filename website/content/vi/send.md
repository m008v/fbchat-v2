# Gửi và trả lời tin nhắn thường

Dùng `SendAPI` khi đã có [phiên đăng nhập](#session) và ID người nhận hoặc nhóm. Với cuộc trò chuyện mã hóa đầu cuối, hãy gửi qua [listener E2EE](#e2ee-listener) bằng JID của cuộc trò chuyện.

## Chọn đúng người nhận {#send-recipient}

Chạy phần khởi tạo và một trong các ví dụ sau trong cùng một coroutine. `data_fb` là dữ liệu phiên của tài khoản gửi. Thay ID mẫu bằng ID của cuộc trò chuyện thử nghiệm mà bạn có quyền dùng.

```python
from fbchat_v2 import SendAPI

sender = SendAPI()
```

<!-- tab:send-user | Một người -->

Truyền ID người dùng kèm `typeChat="user"`.

```python
result = await sender.send(
    data_fb,
    "Hello!",
    threadID="100000000001",
    typeChat="user",
)
```

<!-- tab:send-group | Nhóm -->

Với nhóm có sẵn, truyền ID nhóm và giữ giá trị mặc định `typeChat=None`. Giá trị `"group"` sẽ gây `ValueError`.

```python
result = await sender.send(data_fb, "Hello team!", threadID="200000000001")
```

<!-- tab:send-many | Nhiều người -->

`typeChat="user"` chấp nhận danh sách ID. Các ID cùng nằm trong **một yêu cầu**. Nếu mỗi người cần nhận một tin riêng, hãy gửi từng người và theo dõi kết quả từng lần.

```python
result = await sender.send(
    data_fb,
    "Can we meet at 10?",
    threadID=["100000000001", "100000000002"],
    typeChat="user",
)
```

<!-- tab:send-reply | Trả lời -->

`threadID` chọn nơi nhận. `messageID` trỏ tới tin gốc trong cuộc trò chuyện đó. Khi trả lời trong nhóm, bỏ `typeChat="user"`.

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

ID không được trống. `contentSend` nhận chuỗi hoặc số nguyên. Chỉ dùng chuỗi rỗng khi gửi kèm [tệp đính kèm](#attachments).

## Kiểm tra kết quả từng lần gửi {#send-handling-responses}

HTTP 200 chỉ cho biết máy chủ đã phản hồi. Bản `v{{version}}` kiểm tra lỗi ở cả cấp ngoài cùng và `payload`, đồng thời yêu cầu `payload.actions[0].message_id` hợp lệ. Khi gửi song song, dùng kết quả trả về từ chính lời gọi đó. `sender.results` có thể đã bị lần gửi khác ghi đè.

```python
if result.get("success") == 1:
    message_id = result["payload"]["messageID"]
    timestamp = result["payload"].get("timestamp")
else:
    error_code = result.get("payload", {}).get("error-code")
    print("Send unconfirmed", error_code if isinstance(error_code, int) else None)
```

| Dấu hiệu | Cách xử lý |
| --- | --- |
| `ValueError` | Sửa ID, loại cuộc trò chuyện hoặc cặp tham số trả lời trước khi gửi lại. |
| `httpx.HTTPStatusError` | Kiểm tra mã HTTP. Nếu phiên hết hạn, đăng nhập lại. |
| `httpx.RequestError`, `error=1` | Kiểm tra cuộc trò chuyện trước khi gửi lại. Mất kết nối, JSON lỗi hoặc thiếu ID có thể khiến kết quả chưa rõ. |

Có thể truyền `client=` để [dùng chung kết nối HTTPX](#httpx). Với chương trình đồng bộ, dùng `send_blocking` và `httpx.Client`. Ứng dụng chịu trách nhiệm đóng client do mình tạo.

## Thao tác với tin đã gửi {#send-message-actions}

Nếu đã chạy bridge, dùng [BridgeActions](#bridge-actions). Với các hàm trực tiếp của bản `v{{version}}`, lưu ý mỗi hàm có kiểu kết quả riêng. Các module có tiền tố `_` là API nội bộ, hãy đối chiếu khi nâng phiên bản.

```python
from fbchat_v2 import editMessage
from fbchat_v2._messaging import _message_requests, _reactions, _unsend
```

| Lời gọi trong coroutine | Kết quả cần kiểm tra |
| --- | --- |
| `await _reactions.func(data_fb, "add", message_id, "👍")` | Trả về `httpx.Response`. Kiểm tra lỗi GraphQL trong nội dung. Dùng `"remove"` cùng emoji để gỡ. |
| `await editMessage.func(data_fb, message_id, "Updated")` | `success=1` xác nhận tác vụ chỉnh sửa đã được gửi qua MQTT. Kiểm tra nội dung thực tế trong cuộc trò chuyện. |
| `await _unsend.func(message_id, data_fb)` | Chỉ thu hồi tin của mình sau khi xác nhận đúng ID. Kiểm tra `success` hoặc `error`. |
| `await _message_requests.func(data_fb)` | Khi thành công, `result["data"]["total_count"]` cho biết số yêu cầu. Các mục nằm ở khóa số nguyên từ `0` trong `result["data"]`. |
