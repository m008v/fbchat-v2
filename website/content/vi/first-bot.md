# Bot Messenger đầu tiên

Bạn sẽ tạo một bot chỉ trả lời `pong` khi người khác gửi `/ping` trong một cuộc trò chuyện E2EE đã chọn. Chuẩn bị Python {{python}} trở lên, một thư mục trống và một người cùng thử.

## 1. Tạo môi trường Python {#first-bot-environment}

Chọn đúng terminal và giữ cửa sổ đó mở đến cuối bài. Nếu đã kích hoạt môi trường riêng cho dự án, chuyển sang bước 2.

<!-- tab:first-unix | macOS / Linux -->
```bash
python3 -m venv .venv
source .venv/bin/activate
```
<!-- tab:first-windows | Windows PowerShell -->
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```
<!-- /tabs -->

## 2. Cài phiên bản {{version}} và khởi tạo dự án {#first-bot-create}

Các lệnh sau dùng bridge có sẵn cho Windows x64, macOS và Linux x64 hoặc ARM64. Trên Windows ARM64, sau khi cài gói Python, [tự biên dịch bridge](#e2ee-setup-method-2-compile-from-source) và cấu hình đường dẫn trước khi gọi `fbchat bridge install`.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
fbchat init my-bot
cd my-bot
```

Dòng kiểm tra phải in `fbchat {{version}}`. Lệnh `bridge install` kiểm tra SHA-256 của bridge. `init` tạo `bot.py`, `README.md`, `requirements.txt` và `.gitignore`. Nếu đã có thư mục `my-bot`, dùng tên mới hoặc vào dự án cũ. CLI không ghi đè.

## 3. Đăng nhập và kiểm tra phiên {#first-bot-login}

```bash
fbchat login
fbchat doctor
```

Nhập tài khoản, mật khẩu và OTP khi CLI hỏi. CLI chỉ lưu phiên sau khi kiểm tra được phiên HTTP và cookie cần cho bridge. Hãy sửa mục báo lỗi trong [kết quả doctor](#cli-doctor) trước khi tiếp tục. Bước này chưa kết nối E2EE.

## 4. Chọn cuộc trò chuyện thử {#first-bot-chat}

Dùng `chatJid` của hội thoại. Giá trị này có thể khác `senderJid` của người gửi. **Đã biết JID thì chuyển sang bước 5.** Nếu chưa biết, tạo tệp `find_chat.py` bên cạnh `bot.py`. Đoạn mã này dùng phiên CLI, chỉ in JID khi nhận lệnh thử qua E2EE và không gửi tin.

```python
import asyncio
import os

from fbchat_v2 import BotContext, MessengerBot, ReconnectPolicy
from fbchat_v2._core._session_config import open_session_storage

bot = MessengerBot(
    "lookup",
    storage=open_session_storage(),
    proxy=os.getenv("FB_HTTP_PROXY") or None,
    reconnect_policy=ReconnectPolicy(max_attempts=3),
)


@bot.command("findchat", e2ee_only=True)
async def show_chat(ctx: BotContext) -> None:
    print(ctx.event.target)


async def main() -> None:
    worker = asyncio.create_task(bot.run())
    try:
        while not bot.ready and not worker.done():
            await asyncio.sleep(0.25)
        if bot.ready:
            print("Ready for /findchat")
        await worker
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped")
```

Chạy `python find_chat.py` trong `my-bot`. Khi thấy `Ready for /findchat`, nhờ người cùng thử gửi `/findchat` trong đúng hội thoại. Đọc JID ở terminal riêng rồi dừng bằng `Ctrl+C` trước khi chạy bot chính. Không chia sẻ mã định danh hoặc toàn bộ sự kiện.

## 5. Nhận câu trả lời đầu tiên {#first-bot-run}

Thay `YOUR_CHAT_JID` bằng JID vừa lấy rồi chạy lại bot. Đặt biến trong cùng terminal chạy Python.

<!-- tab:run-unix | macOS / Linux -->
```bash
export FB_CHAT_JID='YOUR_CHAT_JID'
python bot.py
```
<!-- tab:run-windows | Windows PowerShell -->
```powershell
$env:FB_CHAT_JID = 'YOUR_CHAT_JID'
python bot.py
```
<!-- /tabs -->

Nhờ tài khoản còn lại gửi đúng `/ping`. Kết quả mong đợi là một tin trả lời `pong`. Bot bỏ qua tin do chính nó gửi và tin từ hội thoại khác. Thiếu `FB_CHAT_JID` thì bot chỉ lắng nghe. Nếu không có phản hồi, xem [cách kiểm tra từng bước](#errors-ping).

> [!NOTE]
> Mẫu này chỉ có `/ping`. Muốn thêm lệnh, xem [BotRouter](#bot) và [năm ví dụ](#examples). Để sử dụng lại phiên, chạy từ cùng thư mục và giữ nguyên khóa. [Cách lưu phiên](#session).
