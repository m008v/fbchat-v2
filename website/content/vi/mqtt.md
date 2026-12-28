# Nhận tin nhắn thường qua MQTT

`listeningEvent` đưa tin nhắn thường vào hàng đợi để ứng dụng đọc bằng `get_message()`. Dùng [listener E2EE](#e2ee-listener) cho cuộc trò chuyện được mã hóa hoặc [MessengerBot](#bot) nếu bạn muốn đăng ký lệnh và hàm xử lý sự kiện.

## Đọc tin và đóng kết nối {#mqtt-consume}

`connect_mqtt()` chạy đến khi listener dừng. Tạo task riêng cho nó, rồi truyền một coroutine `handle` để xử lý từng tin trong cuộc trò chuyện đã chọn. Ví dụ bỏ qua tin do chính tài khoản gửi.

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

`None` có thể báo hết thời gian chờ hoặc listener đã dừng và hàng đợi đã hết tin. Kiểm tra cả trạng thái trước khi lặp tiếp để tránh vòng lặp bận. `await task` cho phép lỗi kết nối truyền về nơi gọi.

## Đọc đúng ID trong sự kiện {#mqtt-standardized-event-structure}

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

- `userID` là tác giả. `replyToID` là đích gửi phản hồi. Trong nhóm, dùng `replyToID` để tránh vô tình nhắn riêng cho tác giả.
- `type` là `"user"` hoặc `"thread"`. Khi dùng [SendAPI](#send), chuyển `"thread"` thành `typeChat=None`. Muốn trích dẫn tin gốc, cần thêm `replyMessage=True` và `messageID` hợp lệ.
- `body` có thể là `None`. `attachments` chỉ mô tả tệp đầu tiên và URL xem trước nếu có. Đừng giả định sự kiện MQTT thường luôn có `mentions`.

## Xử lý khi hàng đợi đầy {#mqtt-queue}

Khi hàng đợi cục bộ đầy, listener bỏ tin cũ nhất và tăng `droppedMessages`. Nếu bộ đếm tăng, đo thời gian chạy của `handle` và chuyển việc chậm sang worker có giới hạn. `bodyResults` chỉ giữ sự kiện mới nhất, nên đọc lặp thuộc tính này có thể bỏ sót tin.

Mã `100` từ máy chủ báo tràn hàng đợi đồng bộ từ xa. Listener yêu cầu đồng bộ lại với số lần thử có giới hạn. Trong bản `v{{version}}`, số thứ tự cũ hoặc không hợp lệ không ghi đè cặp `lastSeqID` và `syncToken` hợp lệ. Tin hợp lệ trong cùng gói vẫn có thể vào hàng đợi.

> [!TIP]
> Listener chỉ lọc tin trùng trong bộ nhớ có giới hạn. Với thao tác khó hoàn tác, lưu cặp `replyToID` và `messageID` đã xử lý để tránh thực hiện hai lần sau khi khởi động lại.

## Kết nối lại và nhận biết lỗi {#mqtt-reconnectpolicy-connectionfailure}

`ReconnectPolicy` mặc định thử lại lỗi mạng với thời gian chờ ban đầu 1 giây, nhân đôi sau mỗi lần, dao động 20% và tối đa 60 giây. Sau 60 giây kết nối ổn định, bộ đếm được đặt lại. `max_attempts=None` không giới hạn số lần thử lại. Ví dụ trên cho phép 5 lần sau lần kết nối đầu tiên. Dùng `0` để tắt thử lại.

Đọc `listener.connection_status` để lấy `state`, `reason`, `attempt` và `next_retry_in` mà không ghi nội dung tin. Bắt `fbchat_v2.ConnectionFailure` ở nơi gọi `listen` và phân loại theo `exc.reason`.

| `state` | Hành động |
| --- | --- |
| `starting`, `connected` | Đợi kết nối hoặc tiếp tục đọc hàng đợi. |
| `reconnecting` | Để listener quản lý lần thử tiếp theo. Tránh tạo thêm vòng lặp kết nối. |
| `auth_required` | [Đăng nhập lại](#session) và tạo listener mới. Thay cả `AccountTransport` cũ nếu có. |
| `fatal`, `stopped` | Đọc nốt tin có sẵn, chờ task kết thúc và xem nguyên nhân trước khi khởi động lại. |
