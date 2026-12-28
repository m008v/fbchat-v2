# Tra cứu API Python

Đối chiếu nơi import, tham số và kiểu kết quả của `fbchat-v2=={{version}}`. Các ví dụ nhận `data_fb` từ [phiên đăng nhập](#session). Dùng `await` trong [coroutine](#async-model) cho các lời gọi bất đồng bộ.

## Import và mở phiên {#api-reference-core}

Các tên công khai trong [`fbchat_v2.__all__`]({{source}}/package_templates/__init__.py) có thể import trực tiếp từ `fbchat_v2`. Trong đó `editMessage`, `changeTheme` và `createNotes` là **module**. Các hàm cùng tên `func` thuộc những module khác nhau.

| Import từ `fbchat_v2` | Lời gọi | Kết quả |
| --- | --- | --- |
| `dataGetHome` | `await dataGetHome(storage=store)` | Dict phiên hoặc `None`. Kiểm tra trước khi đọc `FacebookID`. |
| `EnvSessionStorage`, `FileSessionStorage`, `EncryptedFileSessionStorage` | `store.load()` | Chuỗi cookie hoặc `None`. Các phương thức này đồng bộ. |
| `RedisSessionStorage` | `await store.load()` | Chuỗi cookie hoặc `None`. Cần cài `redis-storage`. |
| `AccountTransport`, `SendRateLimit` | `async with AccountTransport(rate_limit=SendRateLimit())` | Phạm vi [HTTPX](#httpx) cho một tài khoản. Gọi `dataGetHome` bên trong khối. |

Các thuộc tính `__version__`, `__author__` và `__license__` cho biết thông tin gói đang chạy. Kiểm tra phiên bản trước khi đối chiếu [mã nguồn phiên]({{source}}/src/_core/_session.py) và [các kho lưu phiên]({{source}}/src/_core/_storage.py).

## Gửi, nhận và tải tệp {#api-reference-messaging}

Import `SendAPI`, `listeningEvent`, `listeningE2EEEvent`, `E2EESendAPI`, `BridgeActions` và `ReconnectPolicy` từ `fbchat_v2`. Import `_attachments` và `_message_requests` từ `fbchat_v2._messaging`.

| Lời gọi | Kiểu trả về và trường cần đọc |
| --- | --- |
| `await SendAPI().send(data_fb, text, thread_id)` | Dict. Khi `success == 1`, đọc `payload["messageID"]`. Khi lỗi, xem `payload["error-description"]` trong [kết quả gửi](#send). |
| `await _attachments.func(paths, data_fb)` | Dict hoặc `None`. Có thể bật `include_error=True` để lấy [chi tiết lỗi tải tệp](#attachments). |
| `await _message_requests.func(data_fb)` | Dict. Khi thành công, `data["total_count"]` đếm số mục. Dùng khóa số nguyên từ `0` để đọc `senderID` và `snippet`. |
| `await mqtt.get_message(timeout=1)` | Với `mqtt = listeningEvent(data_fb)` đang chạy, nhận dict [sự kiện MQTT](#mqtt) hoặc `None` khi hết thời gian chờ. |
| `await listener.send_e2ee_message(chat_jid, text)` | Dict từ [listener E2EE](#e2ee-listener). Nếu `deliveryStatus == "unknown"`, riêng `messageId` chưa xác nhận đã giao tin. |
| `await E2EESendAPI(listener=listener).asend(chat_jid, text)` | Dict có `success`, `error` hoặc `uncertain`. Khi `uncertain == 1`, `payload["retryable"]` là `False`. |
| `listener.actions` | Đối tượng [`BridgeActions`](#bridge-actions) của bridge đang kết nối. Lấy lại sau khi kết nối lại. |

[`E2EESendAPI`]({{source}}/src/_messaging/_send_e2ee.py) còn có tên `sendingE2EEEvent`. `send` là bản đồng bộ của `asend`. Khi có lỗi, lớp này dùng khóa `payload["error-decription"]` theo đúng cách viết trong gói.

Cả hai listener đều chạy `connect_mqtt()` trong một task và nhận `reconnect_policy=ReconnectPolicy(max_attempts=5)` khi khởi tạo. Khi dừng, dùng `await mqtt.disconnect()` cho MQTT hoặc `listener.stop()` cho `listeningE2EEEvent`, sau đó chờ task kết thúc.

## Thả cảm xúc, sửa và thu hồi tin nhắn {#api-reference-reaction-edit-unsend}

Ba hàm dưới đây dùng cho tin nhắn thường. Gọi riêng từng hàm với ID tin nhắn cần xử lý. Để thử sửa hoặc thu hồi, chọn một tin thử do tài khoản hiện tại gửi. Với tin nhắn mã hóa, dùng [thao tác E2EE trên bridge](#bridge-actions).

```python
from fbchat_v2 import editMessage
from fbchat_v2._messaging import _reactions, _unsend


async def react(data_fb, message_id, emoji, *, remove=False):
    action = "remove" if remove else "add"
    return await _reactions.func(data_fb, action, message_id, emoji)


async def edit(data_fb, message_id, new_text):
    result = await editMessage.func(data_fb, message_id, new_text)
    if result.get("success") != 1:
        raise RuntimeError("Edit request failed")
    return result["data"]["messageID"]


async def unsend(data_fb, message_id):
    result = await _unsend.func(message_id, data_fb)
    return result.get("success") == 1
```

| Hàm thư viện | Hợp đồng trả về |
| --- | --- |
| [`_reactions.func`]({{source}}/src/_messaging/_reactions.py) | `httpx.Response` sau khi kiểm tra mã HTTP. Cần truyền emoji cả khi gỡ. Mã 2xx vẫn có thể đi kèm lỗi GraphQL. |
| [`editMessage.func`]({{source}}/src/_messaging/_editMessage.py) | Dict từ `editMessage.editMessage`. `success == 1` xác nhận đã phát yêu cầu qua MQTT. Kiểm tra nội dung mới trong cuộc trò chuyện. |
| [`_unsend.func`]({{source}}/src/_messaging/_unsend.py) | Dict có `success` hoặc `error` và `messages`. ID tin nhắn đứng trước phiên. |

## Chủ đề hội thoại và Messenger Notes {#api-reference-theme-messenger-notes}

`await changeTheme.listThemes(data_fb)` trả về dict có `data` và `total_count` khi thành công. `findTheme` có thể khớp một phần tên. Ví dụ kiểm tra tên đầy đủ trước rồi truyền ID số của chủ đề. Vì hàm đổi chủ đề tra cứu lại, hãy đối chiếu cả ID sau khi gửi.

```python
from fbchat_v2 import changeTheme


async def apply_theme(data_fb, thread_id, name):
    if name.strip().lower() == "list":
        raise ValueError("Use listThemes to browse themes")
    match = await changeTheme.findTheme(data_fb, name)
    if match.get("success") != 1 or match["data"].get("name") != name:
        raise ValueError("Select an exact theme name")
    theme_id = str(match["data"]["id"])
    if not theme_id.isdecimal():
        raise ValueError("Expected a numeric theme ID")
    result = await changeTheme.changeTheme(data_fb, str(thread_id), theme_id)
    if result.get("success") != 1:
        raise RuntimeError("Theme request failed")
    if str(result["data"]["themeID"]) != theme_id:
        raise RuntimeError("Theme ID changed. Check the conversation.")
    return theme_id
```

[`changeTheme.changeTheme`]({{source}}/src/_messaging/_changeTheme.py) xác nhận đã phát yêu cầu. Kiểm tra lại chủ đề trong cuộc trò chuyện. Với [Messenger Notes]({{source}}/src/_messaging/_createNotes.py), `await createNotes.checkNote(data_fb)` chỉ cho biết `data["has_notes"]` khi thành công. Muốn xóa hoặc thay ghi chú, cần biết ID của ghi chú cũ.

```python
from fbchat_v2 import TransportError, createNotes


async def replace_note(data_fb, note_id, text):
    try:
        result = await createNotes.recreateNote(
            data_fb, note_id, text, privacy="FRIENDS"
        )
    except TransportError as exc:
        if getattr(exc, "deleted", False):
            raise RuntimeError("Old note deleted. Check the new note.") from exc
        raise
    if result.get("deleted"):
        raise RuntimeError("Old note deleted. Check the new note.")
    if result.get("success") != 1:
        raise RuntimeError("Note replacement failed")
    return result["data"]["created"]
```

> [!WARNING]
> `recreateNote` xóa ghi chú cũ trước khi tạo ghi chú mới. Nếu bước tạo thất bại, kiểm tra trạng thái trên Messenger trước khi gọi lại. Khi chỉ cần tạo hoặc xóa, dùng riêng `await createNotes.createNote(data_fb, text)` hoặc `await createNotes.deleteNote(data_fb, note_id)`.

## Bot và các loại sự kiện {#api-reference-events}

Tạo `MessengerBot(name, storage=store)`, gắn `BotRouter` bằng `bot.include_router(router)` và chạy `await bot.run()`. Với nhiều tài khoản, dùng `await BotManager(bots).run()`. Các lớp này đều được import từ `fbchat_v2`.

`@bot.on_message` chuyển `BotMessage` cho hàm xử lý văn bản. Để nhận cả tin chỉ có tệp hoặc sự kiện khác, dùng `@bot.on_event(kind)`. Hàm xử lý nhận `BotContext` và đọc `BotEvent` qua `ctx.event`. `target` là số nguyên cho hội thoại thường, chuỗi JID cho E2EE hoặc `None` nếu thiếu đích.

| `EventKind` | Các trường của `BotEvent` |
| --- | --- |
| `message` | `text`, `message_id`, `reply_to_id` và `attachments` gồm các `BotAttachment`. |
| `reaction` | `emoji` và `message_id`. `is_unreaction` là `True` khi gỡ cảm xúc. |
| `edit`, `unsend` | `message_id` của tin gốc. Sự kiện sửa có thêm `text` và `edit_count`. |
| `typing` | `is_typing` cho biết người gửi bắt đầu hay dừng nhập. |
| `read_receipt`, `delivery_receipt`, `played_receipt` | Đọc `watermark_ts`, `message_ids` và `receipt_type` tùy nguồn sự kiện. |

Tra [khai báo kiểu và bộ chuyển đổi sự kiện]({{source}}/src/_messaging/_router.py) để xem trường tùy chọn và giá trị mặc định. Xem [bot mẫu](#examples-framework) để đăng ký lệnh và bộ lọc.

## Số liệu và webhook {#api-reference-operations}

| Import | Lời gọi | Kết quả |
| --- | --- | --- |
| `fbchat_v2` | `BotMetrics(hook=callback)`, `bot.metrics.snapshot()` | Hook nhận `MetricUpdate`. Snapshot trả về `MetricsSnapshot`. |
| `fbchat_v2` | `prometheus_metrics(metrics_by_account)`, `manager.prometheus()` | Chuỗi định dạng Prometheus. `manager.health()` và `manager.liveness()` trả về dict cho [giám sát](#observability). |
| `fbchat_v2.webhook` | `create_health_app(manager)` | Ứng dụng `aiohttp.web.Application`. Dùng `WebhookAdapter` và `WebhookRetryPolicy` để tích hợp [webhook](#webhooks). |
| `fbchat_v2.webhook` | `sign_webhook(secret, timestamp, purpose, body)` | Chuỗi chữ ký. `secret` và `body` là bytes, `purpose` nhận `"event"` hoặc `"reply"`. |

Module [`fbchat_v2.webhook`]({{source}}/package_templates/webhook.py) cần gói bổ sung `webhook` và cung cấp ba tên header `DELIVERY_HEADER`, `TIMESTAMP_HEADER` và `SIGNATURE_HEADER`.

## Ngoại lệ và kết quả lỗi {#api-reference-exceptions}

| Ngoại lệ từ `fbchat_v2` | Nơi kiểm tra |
| --- | --- |
| `SessionStorageError` | Đường dẫn, quyền đọc, khóa và phiên đã lưu. Không in cookie hoặc nội dung tệp. |
| `TransportError` | `reason`, `retry_after` và `session_refreshed`. Làm mới phiên không bảo đảm thao tác trước đó đã hoàn tất. |
| `ConnectionFailure` | `reason` và `retryable`. Chỉ lỗi `network` được đánh dấu có thể thử kết nối lại. |
| `BotError` | Trạng thái sẵn sàng, tài khoản và đích gửi của [bot](#bot). |

Một số hàm trả về dict lỗi hoặc `None`. Khi tích hợp, kiểm tra cả ngoại lệ lẫn kết quả theo từng hàm. Xem thêm [xử lý lỗi](#errors), [thao tác Facebook](#features) và [quản trị nhóm](#threads).
