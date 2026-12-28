# Viết bot với MessengerBot

`MessengerBot` quản lý một tài khoản và nhận sự kiện qua Go bridge. `BotRouter` chọn hàm xử lý cho từng sự kiện. `BotContext` đưa sự kiện, tham số lệnh và thao tác trả lời vào cùng một chỗ. Nếu chỉ cần thử `/ping`, hãy bắt đầu với [bot dòng lệnh](#first-bot).

## Tạo lệnh và giới hạn người gửi {#bot-commands}

[Cài bridge](#e2ee-setup) và [đăng nhập](#session) trước khi chạy. Đặt `FB_CHAT_JID` thành JID của cuộc trò chuyện E2EE dùng để thử và `FB_ADMIN_ID` thành ID của người sẽ gửi lệnh từ tài khoản khác. Ví dụ dùng cùng hàm mở kho phiên với [bot mẫu của dự án]({{source}}/examples/05_framework_bot.py).

```python
import asyncio
import os

from fbchat_v2 import BotContext, BotRouter, MessengerBot
from fbchat_v2._core._session_config import open_session_storage

admin_id = os.environ["FB_ADMIN_ID"].strip()
chat = os.environ["FB_CHAT_JID"].strip()
if not admin_id or not chat:
    raise ValueError("Set FB_ADMIN_ID and FB_CHAT_JID")

bot = MessengerBot("support", storage=open_session_storage())
commands = BotRouter()


@commands.command(
    "ping",
    aliases=("p",),
    allowed_senders={admin_id},
    e2ee_only=True,
    when=lambda event: event.target == chat,
)
async def ping(ctx: BotContext) -> None:
    result = await ctx.reply("pong")
    if result.get("deliveryStatus") == "unknown":
        print("Check delivery before retrying")


bot.include_router(commands)
asyncio.run(bot.run())
```

Gửi `/p` trong cuộc trò chuyện đã chọn. Tài khoản có quyền sẽ nhận `pong`. Nếu gửi `/P one  two`, `ctx.command` là `"p"`, `ctx.args` là `("one", "two")` và `ctx.raw_args` giữ khoảng trắng giữa hai từ. Muốn dùng `!ping`, đặt `prefix="!"` trên decorator.

- `allowed_senders` so với `event.sender_id`. `None` bỏ giới hạn người gửi, còn tập rỗng khóa lệnh. Loại bỏ chuỗi rỗng khi đọc danh sách ID từ cấu hình.
- `when` là hàm đồng bộ trả về giá trị đúng hoặc sai. Kiểm tra `event.target` ở đây để giới hạn cuộc trò chuyện. Tin thường dùng thread ID kiểu `int`, tin E2EE dùng JID kiểu `str`.
- Bật một trong hai bộ lọc `e2ee_only` và `regular_only`, hoặc bỏ cả hai để nhận tin từ cả hai kênh.

## Thứ tự chạy và middleware {#bot-routing}

`@bot.on_message` nhận `BotMessage` có văn bản. Bot lần lượt gọi các callback này trước khi chuyển sự kiện sang router. Nếu cả hai nơi cùng trả lời `/ping`, người gửi có thể nhận hai tin. [Webhook](#webhooks) cũng đăng ký qua `on_message` nên cần kiểm soát riêng nội dung được chuyển đi.

Router xét các route trực tiếp theo thứ tự đăng ký rồi mới duyệt router con. Lệnh mặc định dùng `stop_on_match=True`. Khi lệnh khớp, router dừng xét các route sau ngay cả khi middleware chặn lệnh. Các decorator sự kiện khác mặc định cho phép xét tiếp. Đặt bộ xử lý văn bản chung trong một router con đứng sau router lệnh để xử lý các tin chưa khớp lệnh. Tin từ người thiếu quyền cũng có thể đến handler chung, nên kiểm tra quyền ở mọi route có thao tác nhạy cảm.

Chèn đoạn sau trước `asyncio.run`. Middleware áp dụng cho từng route khớp. Gọi `await call_next()` đúng một lần để đi tiếp hoặc `return` để dừng. `ctx.state` chỉ tồn tại trong lần xử lý route đó.

```python
@bot.use
async def check_target(ctx: BotContext, call_next) -> None:
    if ctx.event.target != chat:
        return
    ctx.state["is_admin"] = ctx.event.sender_id == admin_id
    await call_next()


@bot.on_error
async def report(ctx: BotContext, error: BaseException) -> None:
    print(ctx.event.kind, type(error).__name__)
```

Router con kế thừa middleware và có thể đặt `@commands.on_error` riêng. Lỗi trong `when` xảy ra trước middleware nên hàm báo lỗi cần xử lý được cả `ctx.state` rỗng. Tránh ghi nội dung tin và thông tin phiên vào log.

## Xử lý tin, tệp và tương tác {#bot-events}

| Decorator | Dữ liệu cần kiểm tra |
| --- | --- |
| `@bot.on_text(pattern=r"^hello\b")` | Regex tìm trong `event.text`. Dùng `^` nếu cần khớp từ đầu tin. |
| `@bot.on_attachment(attachment_type="image")` | Bất kỳ phần tử nào trong `event.attachments` cũng có thể là ảnh khớp bộ lọc. |
| `@bot.on_reaction()` | Xem `event.emoji` và `event.is_unreaction` để phân biệt thả với gỡ cảm xúc. |
| `@bot.on_edit()` và `@bot.on_unsend()` | Đối chiếu `event.message_id`. Kiểm tra `event.target` trước khi gửi vào cuộc trò chuyện. |
| `@bot.on_typing()` | `event.is_typing` biểu thị bắt đầu hoặc dừng gõ. |

`await ctx.reply(text)` trích dẫn tin hiện tại, `await ctx.send_text(text)` gửi tin mới và `await ctx.react("👍")` cần ID tin. Trong handler đã lọc ảnh, chọn tệp bằng `image = next(a for a in ctx.event.attachments if a.type == "image")` rồi tải bằng `await ctx.download_attachment(image)`. Xem thêm [các thao tác qua bridge](#bridge-actions).

## Đọc trạng thái giao, đọc và phát {#bot-receipts}

Một sự kiện E2EE có thể xác nhận nhiều tin. Mỗi handler khớp chạy một lần cho cả nhóm. Có thể gắn cùng một hàm cho ba loại sự kiện trước khi chạy bot.

```python
@bot.on_event("delivery_receipt")
@bot.on_read_receipt()
@bot.on_event("played_receipt")
async def receipt(ctx: BotContext) -> None:
    event = ctx.event
    if event.e2ee:
        print(event.receipt_type, len(event.message_ids))
    else:
        print("Read through", event.watermark_ts)
```

`message_id` là ID đầu tiên của nhóm. Trong tối đa 256 phần tử đầu vào, bộ phân tích giữ tối đa 64 ID hợp lệ, không trùng, theo thứ tự nhận. Với tin thường, `read_receipt` dùng `watermark_ts` theo mili giây và `message_ids` rỗng. Mặc định bot bỏ sự kiện của chính tài khoản, kể cả biên nhận `sender`, `read-self` và `played-self`. Nếu bật `include_self_events=True`, nhớ chặn vòng lặp tự trả lời.

## Chọn đúng bot mẫu để sửa {#bot-source}

| Điểm bắt đầu | Nơi cấu hình |
| --- | --- |
| [`fbchat init`](#first-bot) | Bot khởi đầu chỉ trả lời `/ping` trong cuộc trò chuyện E2EE được chọn qua `FB_CHAT_JID`. |
| [`examples/05_framework_bot.py`]({{source}}/examples/05_framework_bot.py) | Dùng decorator và `include_router` khi cần thêm nhóm lệnh hay middleware. |
| [`src/main.py`]({{source}}/src/main.py) | Bot chạy từ mã nguồn có bảng `_handlers` riêng cho `/help`, `/ping`, `/id`, `/echo`, `/search` và `/unsend`. |

Với `src/main.py`, sao chép `src/config.example.json` thành `src/config.json` nếu chưa có, chọn `prefix`, thay ID mẫu trong `admins` và giữ `log_message_content` cùng `debug_errors` ở `false`. Danh sách quản trị trống sẽ khóa `/unsend`. Lệnh này chỉ thu hồi tin E2EE gần nhất mà bot còn lưu ID trong cuộc trò chuyện đó. Script đọc `FB_COOKIES` hoặc `FB_SESSION_KEY` để mở phiên. Khi tự đặt `FB_SESSION_FILE`, cần cấp cả khóa tương ứng.
