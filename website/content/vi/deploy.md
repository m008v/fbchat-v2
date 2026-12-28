# Triển khai và vận hành bot

Dùng Docker Compose để thử [bot khởi đầu](#first-bot) với một tài khoản. Khi ứng dụng cần nhiều tài khoản, hãy tạo một [`MessengerBot`](#bot) cho mỗi phiên và dùng `BotManager` để quản lý chúng trong cùng một tiến trình hoặc chia cho nhiều worker.

## Chạy một tài khoản bằng Docker Compose {#deploy-docker}

Chạy từ thư mục gốc của bản Git v{{version}} có [Dockerfile]({{source}}/Dockerfile) và [docker-compose.yml]({{source}}/docker-compose.yml). Đặt `FB_CHAT_JID` trong môi trường của Compose để bật `/ping` ở đúng cuộc trò chuyện. Có thể đặt thêm [`FB_HTTP_PROXY`](#httpx-proxy).

```bash
git submodule update --init --recursive bridge-e2ee/meta
docker compose config --quiet
docker compose build bot
docker compose run --rm bot fbchat login
docker compose run --rm bot fbchat doctor
docker compose up -d bot
docker compose logs --tail 50 bot
```

`fbchat doctor` kiểm tra môi trường, bridge và điều kiện dùng phiên. Để xác nhận kết nối E2EE, gửi `/ping` từ tài khoản khác trong cuộc trò chuyện đã chọn và kiểm tra phản hồi `pong`. Nếu chưa có phản hồi, kiểm tra lại JID và trạng thái kết nối trong log.

Image biên dịch Go bridge cùng phiên bản với thư viện, ghi lại SHA-256 của binary và chạy `python -m fbchat_v2._starter` bằng UID 10001. Compose đặt hệ thống tệp gốc ở chế độ chỉ đọc và dùng `tmpfs` cho `/tmp`. Muốn chạy bot tự viết, cần đóng gói mã ứng dụng, cài các extra mà nó dùng và đổi lệnh khởi động. Container mẫu chưa có máy chủ HTTP giám sát.

> [!WARNING]
> Volume `fbchat-session` gắn vào `/app/.state` chứa phiên đã mã hóa. Volume `fbchat-keys` gắn vào `/app/.config` chứa khóa mở phiên. Bảo vệ và sao lưu riêng cả hai. Dùng `docker compose stop bot` khi cần dừng. [`docker compose down -v`](https://docs.docker.com/reference/cli/docker/compose/down/) xóa cả hai volume.

## Tách phiên cho nhiều tài khoản {#deploy-accounts}

Khi chạy Python trực tiếp, [cài bridge](#e2ee-setup) và extra `encrypted-storage`. Ví dụ dưới dùng hai tệp phiên cùng hai khóa độc lập do hệ thống quản lý bí mật cấp. Với mỗi tài khoản, chạy `fbchat login` một lần trong thư mục làm việc của ứng dụng. Đặt `FB_SESSION_FILE` và `FB_SESSION_KEY` cho từng lần đăng nhập theo bảng.

| Bí danh | `FB_SESSION_FILE` | Biến chứa giá trị cần cấp cho `FB_SESSION_KEY` |
| --- | --- | --- |
| `support` | `.state/support.enc` | `FB_SUPPORT_SESSION_KEY` |
| `orders` | `.state/orders.enc` | `FB_ORDERS_SESSION_KEY` |

```python
import asyncio
import os

from fbchat_v2 import BotManager, EncryptedFileSessionStorage, MessengerBot


def account(alias: str) -> MessengerBot:
    prefix = "FB_" + alias.upper()
    return MessengerBot(
        alias,
        storage=EncryptedFileSessionStorage(
            f".state/{alias}.enc", key=os.environ[f"{prefix}_SESSION_KEY"]
        ),
        proxy=os.getenv(f"{prefix}_PROXY") or None,
    )


async def main() -> None:
    support = account("support")
    orders = account("orders")
    manager = BotManager([support, orders])
    await manager.run()


asyncio.run(main())
```

Gắn router cho từng bot trước `manager.run()`. Đoạn trên khởi động hai listener và chờ sự kiện. Mỗi bot có bộ đếm riêng. `BotManager` từ chối bí danh, kho phiên hoặc đối tượng `BotMetrics` dùng chung giữa các bot. Bí danh dài 1 đến 48 ký tự ASCII, bắt đầu bằng chữ cái và chỉ gồm chữ, số, `_` hoặc `-`. Chọn tên vai trò thay vì ID cá nhân vì bí danh xuất hiện trong [metrics](#observability-metrics).

## Chia tài khoản cho nhiều worker {#deploy-workers}

`shard_count` là tổng số phần, `shard_index` bắt đầu từ 0 và nhỏ hơn `shard_count`. Cùng danh sách bí danh và số phần sẽ cho cùng cách phân bổ. Với hai phần, chạy một worker ở chỉ số 0 và một ở chỉ số 1. Với hai bí danh trên, phần 0 nhận `orders` và phần 1 nhận `support`. Nếu dùng bí danh khác, nhiều tài khoản có thể rơi vào cùng một phần và để trống phần còn lại.

Khi cần worker dự phòng, cài extra `redis-storage` và dùng chung Redis, namespace cùng cấu hình chia phần. Có thể chạy thêm một worker cùng chỉ số để chờ tiếp quản. Thay hàm `main` trong ví dụ trên bằng đoạn sau, giữ hàm `account` và dòng `asyncio.run(main())` ở cuối.

```python
from redis.asyncio import Redis


async def main() -> None:
    client = Redis.from_url(os.environ["FB_REDIS_URL"])
    try:
        manager = BotManager(
            [account("support"), account("orders")],
            redis=client,
            namespace="prod",
            shard_index=int(os.environ["SHARD_INDEX"]),
            shard_count=int(os.environ["SHARD_COUNT"]),
        )
        await manager.run()
    finally:
        await client.aclose()
```

Redis cấp quyền giữ từng tài khoản trong 30 giây qua khóa `<namespace>:account-lease:<alias>`. Worker giữ quyền thử gia hạn sau mỗi 10 giây chờ. Worker dự phòng chờ ở trạng thái `standby` khi khóa còn thuộc worker khác. Mỗi worker cần tự truy cập được đúng phiên khi đến lượt chạy. Việc truyền Redis cho manager chỉ điều phối quyền chạy. Muốn lưu phiên trong Redis, cấu hình [`RedisSessionStorage`](#session) riêng cho từng tài khoản.

## Dừng, khởi động lại và tiếp quản {#deploy-restart}

- **Mất kết nối tạm thời.** Theo dõi trạng thái kết nối và bộ đếm reconnect trước khi khởi động lại. Compose mẫu đặt `on-failure:5`, chỉ thử khởi động lại tối đa năm lần khi tiến trình thoát lỗi.
- **Mất quyền giữ tài khoản.** Nếu hết hạn hoặc gia hạn thất bại, worker chặn các thao tác ghi còn chờ, dừng listener và chuyển sang `lease_lost`. Lệnh đã bắt đầu ghi có thể hoàn tất. Đối chiếu kết quả trước khi gửi lại.
- **Phiên cần xác thực.** Khi thấy `auth_required`, kiểm tra lại đúng tệp và khóa, [đăng nhập lại](#session) nếu cần rồi khởi động lại worker. Bot khác trong manager vẫn có thể đang chạy khi một tài khoản đã dừng.
- **Dừng có kiểm soát.** Ngừng nhận công việc mới, chờ các lệnh đang xử lý, hủy và đợi tác vụ `manager.run()` hoàn tất trước khi đóng Redis. Theo dõi [readiness và liveness](#observability-probes) theo từng worker, đặc biệt khi có cả worker dự phòng và [webhook dùng chung](#webhooks-redis).
