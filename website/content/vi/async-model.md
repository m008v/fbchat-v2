# Async và vòng đời ứng dụng

Khởi tạo phiên, gửi tin và kết nối listener đều cần thời gian chờ I/O. Trong mã bất đồng bộ, dùng `await` để vòng lặp sự kiện tiếp tục nhận tin trong lúc chờ.

## Chạy một chương trình Python {#async-model-cli-application-entry-point}

Cấp `FB_COOKIES` cho tiến trình theo [hướng dẫn về phiên](#session-from-cookies-to-datafb). Lưu đoạn sau vào `check_session.py` rồi chạy `python check_session.py`. Ví dụ chỉ kiểm tra khả năng mở phiên, không gửi tin.

```python
import asyncio

from fbchat_v2 import AccountTransport, EnvSessionStorage, TransportError, dataGetHome


async def check_session() -> None:
    async with AccountTransport():
        try:
            session = await dataGetHome(storage=EnvSessionStorage("FB_COOKIES"))
        except ValueError:
            raise RuntimeError("Check the FB_COOKIES format and account") from None
        except TransportError as exc:
            raise RuntimeError(exc.reason) from None
        if session is None:
            raise RuntimeError("Session unavailable")
        print("Session OK")


if __name__ == "__main__":
    asyncio.run(check_session())
```

Khối `async with` đóng kết nối khi hàm kết thúc, kể cả khi có lỗi. Nếu cần gọi thêm API cho tài khoản đó, đặt chúng sau khi kiểm tra `session` và trước khi thoát khỏi khối.

## Khi ứng dụng đã có event loop {#async-model-when-app-already-has-an-event-loop}

Trong notebook hỗ trợ `await`, import hàm ở trên rồi gọi trực tiếp. Trong máy chủ web, gọi hàm từ handler bất đồng bộ hoặc khởi chạy bot ở bước startup của ứng dụng.

```python
from check_session import check_session

await check_session()
```

Chỉ đặt `asyncio.run()` ở điểm vào của chương trình độc lập. Tạo transport, listener và task trên cùng một event loop rồi đóng chúng trước khi loop dừng.

## Giới hạn số tác vụ đồng thời {#async-model-controlled-concurrency}

Ví dụ này nhận một lô nhỏ gồm các hàm đọc dữ liệu độc lập. Mỗi hàm không có tham số và trả về coroutine khi được gọi. Tối đa ba lượt đọc hoạt động cùng lúc.

```python
import asyncio


async def read_batch(operations):
    slots = asyncio.Semaphore(3)

    async def read(operation):
        async with slots:
            return await asyncio.wait_for(operation(), timeout=15)

    tasks = [asyncio.create_task(read(op)) for op in operations]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
```

Kết quả cùng thứ tự với đầu vào. Khi một lượt đọc ném ngoại lệ hoặc hết thời gian, hàm hủy các task còn lại rồi chờ chúng dọn dẹp tài nguyên. Nếu API trả về `{"error": 1}`, hãy kiểm tra kết quả trong hàm đọc và chủ động ném ngoại lệ nếu muốn dừng cả lô. Với luồng sự kiện liên tục, thay danh sách task bằng [hàng đợi có giới hạn](#mqtt-queue). Để kiểm soát tốc độ gửi, dùng [SendRateLimit](#httpx-limits).

## Dừng listener và đóng tài nguyên {#async-model-shutdown}

1. Giữ tham chiếu tới task chạy `listener.connect_mqtt()`. Chuyển dữ liệu từ callback đồng bộ về loop bằng `loop.call_soon_threadsafe`.
2. Tách lời gọi chặn như `wait_until_connected` ra khỏi loop bằng `asyncio.to_thread`. Dùng timeout hữu hạn và [kiểm tra trạng thái E2EE](#e2ee-listener-start).
3. Khi dừng, ngừng nhận việc mới, hủy và chờ task listener trong `finally`. Nếu bắt `CancelledError` để dọn dẹp, hãy phát lại ngoại lệ đó.
4. Đóng HTTP client và Redis do bạn sở hữu sau khi các task đã kết thúc. Tạo listener E2EE mới cho lần chạy sau.
