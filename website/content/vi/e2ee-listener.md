# Nhận và trả lời tin E2EE

Sau khi [cài bridge](#e2ee-setup), dùng `listeningE2EEEvent` để nhận cả sự kiện thường và E2EE trong cùng một tiến trình. Đăng ký callback trước khi kết nối và chờ cả hai kênh sẵn sàng trước khi gửi.

## Chuyển sự kiện về asyncio {#e2ee-listener-start}

`on_message` nhận hàm đồng bộ chạy trên luồng đọc sự kiện của bridge. Dùng `loop.call_soon_threadsafe` để thao tác với `asyncio.Queue` trên event loop. Ví dụ chỉ nhận lệnh `/ping` từ người khác trong cuộc trò chuyện đã chọn.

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

Khi hàng đợi đầy, ví dụ bỏ lệnh mới và báo quá tải. `wait_until_connected` trả về `False` khi hết hạn hoặc listener dừng, và ném lại lỗi khởi động nếu có. Ví dụ dừng sau một lần chờ. Nếu trạng thái vẫn là `reconnecting`, ứng dụng có thể chờ thêm trên cùng listener.

## Phân biệt sự kiện từ bridge {#e2ee-listener-important-event-types}

| `event["type"]` | Ý nghĩa |
| --- | --- |
| `ready`, `e2eeConnected` | Kênh thường và kênh mã hóa báo trạng thái riêng. Chỉ nhận `ready` chưa đủ để gửi E2EE. |
| `message`, `e2eeMessage` | Tin thường dùng `threadId`. Tin mã hóa đã giải mã dùng `chatJid`. |
| `reaction`, `e2eeReaction`, `messageEdit`, `messageUnsend` | Tương tác với tin đã có. Xem [BotRouter](#bot) để xử lý qua decorator. |
| `typing`, `readReceipt`, `e2eeReceipt` | Trạng thái đang nhập và biên nhận của cuộc trò chuyện. |
| `error`, `bridge_fatal`, `potential_message_gap` | Xem `listener.connection_status`. Báo lỗi kết thúc hoặc nguy cơ thiếu tin cho hệ thống giám sát. |

## Đọc dữ liệu e2eeMessage {#e2ee-listener-e2eemessage-structure}

Ví dụ rút gọn này dùng JID của cuộc trò chuyện cá nhân. `attachments`, `mentions` và `replyTo` có thể vắng mặt. Không ghi toàn bộ sự kiện vào log vì `data` chứa nội dung đã giải mã.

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

## Trả lời đúng tin gốc {#e2ee-listener-sending-replying-e2ee-messages}

Dùng `chatJid` làm đích gửi và giữ nguyên cặp `id`, `senderJid` của tin gốc. Để gửi tin mới, bỏ hai tham số `reply_to_`. Với kênh thường của cùng bridge, dùng `await listener.send_message(thread_id, text, reply_to_id=message_id)` với `thread_id` là số nguyên.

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

Chạy trong coroutine với `data_fb` từ [phiên đăng nhập](#session) và thay JID mẫu bằng JID thử nghiệm.

```python
await run_e2ee(data_fb, "100000000001@msgr", reply_ping)
```

## Phân biệt ACK và kết quả chưa rõ {#e2ee-listener-delivery-status}

Kiểm tra `deliveryStatus` với văn bản E2EE và tin thường dạng văn bản, ảnh hoặc tệp gửi qua bridge. Một ACK cho biết bridge nhận được xác nhận gửi. Muốn biết người nhận đã đọc hay chưa, cần xem sự kiện biên nhận riêng.

| Kết quả | Cách xử lý |
| --- | --- |
| `acknowledged` | Có thể dùng `messageId` để tham chiếu tin. Với tin thường, ACK phải khớp ID tạm và có ID của máy chủ. |
| `unknown` | Người nhận có thể đã nhận tin. E2EE vẫn có thể có `messageId` do phía gửi tạo. Kiểm tra cuộc trò chuyện trước khi quyết định gửi lại. |
| Ngoại lệ | Phân biệt lỗi đầu vào, lỗi kết nối và từ chối của máy chủ. Nếu chưa biết yêu cầu đã gửi đi chưa, giữ trạng thái chưa xác nhận. |

Nếu chỉ cần gửi, dùng `E2EESendAPI` độc lập trong coroutine. Kiểu kết quả này đặt `deliveryStatus` trong `payload` và đánh dấu `uncertain=1`, `payload.retryable=False` khi trạng thái là `unknown`. Với listener đang chạy, dùng `E2EESendAPI(listener=listener)` để tái sử dụng kết nối.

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

## Khôi phục kết nối và dừng listener {#e2ee-listener-recovery}

Go tự kết nối lại khi socket gián đoạn. Python dùng [ReconnectPolicy](#mqtt-reconnectpolicy-connectionfailure) cho các lần khởi động, kiểm tra phục hồi và thay tiến trình khi bridge hỏng. Trạng thái `auth_required` yêu cầu [đăng nhập lại](#session). Kết nối lại thành công không tự giải quyết các tin có trạng thái `unknown`.

- Mặc định `e2ee_memory_only=True` giữ thiết bị trong RAM. Nếu tiến trình chết và mất trạng thái, listener báo `device_state_lost` và dừng thay vì tự ghép thiết bị mới.
- Để giữ thiết bị qua các lần khởi động, đặt `e2ee_memory_only=False` và `device_path=".state/e2ee_device.json"`. Dùng tệp riêng cho từng tài khoản và [bảo vệ tệp](#security) như thông tin đăng nhập.
- `stop()` đánh thức các luồng đang chờ. Hủy và chờ task như ví dụ trên cho phép worker đóng bridge. Mỗi instance chỉ chạy một lần. Chờ task cũ kết thúc rồi mới tạo listener mới.
