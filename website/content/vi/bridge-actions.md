# Tương tác và gửi tệp qua bridge

Khi [listener đã sẵn sàng](#e2ee-listener), lấy `listener.actions` để dùng lại tiến trình bridge. Mỗi `BridgeActions` gắn với một tiến trình cụ thể. Nếu watchdog thay tiến trình, hãy lấy lại thuộc tính này trước thao tác tiếp theo.

## Chọn thao tác theo cuộc trò chuyện {#bridge-actions-methods}

Các phương thức trong bảng đều dùng `await`. Với tin thường, `thread_id` là số nguyên dương 64 bit có dấu. Với E2EE, lấy `chat_jid` và `sender_jid` từ sự kiện gốc để tham chiếu đúng cuộc trò chuyện và tác giả.

| Thao tác | Tin thường | E2EE |
| --- | --- | --- |
| Thả cảm xúc | `send_reaction(thread_id, message_id, emoji)` | `send_e2ee_reaction(chat_jid, message_id, sender_jid, emoji)` |
| Sửa tin | `edit_message(message_id, new_text)` | `edit_e2ee_message(chat_jid, message_id, new_text)` |
| Thu hồi | `unsend_message(message_id)` | `unsend_e2ee_message(chat_jid, message_id)` |
| Đang nhập | `send_typing_indicator(thread_id, is_typing, is_group=False, thread_type=1)` | `send_e2ee_typing(chat_jid, is_typing)` |

Chỉ sửa hoặc thu hồi tin của chính tài khoản sau khi kiểm tra ID. Với tin thường, `await listener.actions.mark_read(thread_id, watermark_ts)` đánh dấu đã đọc đến mốc thời gian tính bằng mili giây. Truyền `0` sẽ dùng thời điểm hiện tại, có thể bao gồm cả tin vừa đến.

## Đọc ảnh ngoài event loop và gửi qua E2EE {#bridge-actions-send-e2ee-images-without-blocking-event-loop}

Ví dụ đọc một ảnh JPEG cục bộ đã được ứng dụng phê duyệt. Giới hạn 8 MiB ở đây do ứng dụng chọn để giảm mức dùng RAM. `BridgeActions` chấp nhận dữ liệu khác rỗng tối đa 100 MiB và tự mã hóa base64 khi gọi JSON-RPC.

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

Giữ nguyên `bytes` sau khi đọc tệp. Khi gửi kèm tên tệp, chỉ truyền tên tối đa 255 ký tự, không chứa dấu phân cách đường dẫn hoặc ký tự điều khiển. Chọn MIME đúng với dữ liệu thực tế.

| Nội dung | Phương thức |
| --- | --- |
| Ảnh hoặc tệp thường | `send_image(thread_id, data, filename)` hoặc `send_file(thread_id, data, filename, mime_type)` |
| Ảnh hoặc video E2EE | `send_e2ee_image(chat_jid, data)` hoặc `send_e2ee_video(chat_jid, data)`, có thể thêm `caption` |
| Âm thanh E2EE | `send_e2ee_audio(chat_jid, data, ptt=True)` cho tin thoại. Dùng `ptt=False` cho âm thanh thường. |
| Tài liệu hoặc nhãn dán E2EE | `send_e2ee_document(chat_jid, data, filename, mime_type)` hoặc `send_e2ee_sticker(chat_jid, data)` |

Với ảnh và tệp thường, kiểm tra [trạng thái ACK](#e2ee-listener-delivery-status) trước khi dùng `messageId`. Kết quả gửi media E2EE có thể khác. Khi mất kết nối giữa chừng, kiểm tra cuộc trò chuyện trước khi gửi lại để tránh trùng tệp.

## Tắt trạng thái đang nhập khi có lỗi {#bridge-actions-manage-cleanup-typing-state}

Truyền một hàm bất đồng bộ `build_response` trả về văn bản. Đặt thao tác tắt trong `finally` để nó vẫn chạy nếu việc tạo câu trả lời hoặc gửi tin thất bại. Tách lỗi khi tắt trạng thái khỏi kết quả gửi để tránh gửi lại một tin đã được xác nhận.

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

## Tải tệp từ sự kiện {#bridge-actions-download}

Trong [BotContext](#bot), `await ctx.download_attachment()` trả về `bytes` của tệp đầu tiên. Truyền một `BotAttachment` cụ thể để chọn tệp khác. Khi làm việc trực tiếp với bridge, dùng đúng hàm theo dữ liệu nhận được.

- `await listener.actions.download_media(url)` trả về `bytes` cho URL media thường. Chỉ dùng URL HTTPS của tệp đính kèm đã kiểm tra nguồn gốc.
- `await listener.actions.download_e2ee_media(direct_path, media_key, media_sha256, media_enc_sha256, media_type, mime_type, file_size)` trả về dict. Kiểm tra `result["data"]` là `bytes` trước khi dùng. Ánh xạ loại `file` thành `document` và `voice` thành `audio`.

> [!WARNING]
> Giữ kín `mediaKey`, `directPath`, URL và dữ liệu đã giải mã. Khi lưu tệp, tự chọn tên và thư mục đích. Không dùng trực tiếp đường dẫn do người gửi cung cấp.
