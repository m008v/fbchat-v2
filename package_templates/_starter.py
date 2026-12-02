"""Bot mẫu chỉ trả lời /ping trong hội thoại E2EE đã chọn."""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from fbchat_v2 import (
    AccountTransport,
    ReconnectPolicy,
    SessionStorageError,
    TransportError,
    dataGetHome,
    listeningE2EEEvent,
)
from fbchat_v2._core._console import configure_utf8_console
from fbchat_v2._core._session_config import open_session_storage


async def main() -> None:
    chat_jid = os.environ.get("FB_CHAT_JID", "").strip()
    storage = open_session_storage()
    async with AccountTransport(proxy=os.environ.get("FB_HTTP_PROXY") or None):
        session = await dataGetHome(storage=storage)
        if session is None:
            raise SessionStorageError("Phiên không dùng được. Chạy fbchat login.")
        listener = listeningE2EEEvent(
            session, reconnect_policy=ReconnectPolicy(max_attempts=5)
        )
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=32)

        def enqueue(message_id: str, sender_jid: str) -> None:
            if not queue.full():
                queue.put_nowait((message_id, sender_jid))

        def receive(event: dict[str, object]) -> None:
            if not chat_jid or event.get("type") != "e2eeMessage":
                return
            data = event.get("data")
            if not isinstance(data, dict):
                return
            sender = str(data.get("senderId") or "")
            message_id = data.get("id")
            if (
                data.get("chatJid") == chat_jid
                and data.get("text") == "/ping"
                and sender
                and sender != str(session["FacebookID"])
                and isinstance(message_id, str)
                and message_id
            ):
                loop.call_soon_threadsafe(
                    enqueue, message_id, str(data.get("senderJid") or "")
                )

        listener.on_message(receive)
        worker = asyncio.create_task(listener.connect_mqtt())
        try:
            ready = await asyncio.to_thread(
                listener.wait_until_connected,
                listener.startup_timeout,
                require_e2ee=True,
            )
            if not ready:
                if worker.done():
                    await worker
                raise RuntimeError("Listener chưa báo E2EE sẵn sàng.")
            print("E2EE sẵn sàng.")
            if not chat_jid:
                print("Đặt FB_CHAT_JID để bật trả lời /ping.")
                await worker
                return

            while not worker.done():
                try:
                    message_id, sender_jid = await asyncio.wait_for(
                        queue.get(), timeout=1
                    )
                except asyncio.TimeoutError:
                    continue
                result = await listener.send_e2ee_message(
                    chat_jid,
                    "pong",
                    reply_to_id=message_id,
                    reply_to_sender_jid=sender_jid,
                )
                if result.get("deliveryStatus") == "unknown":
                    print("Chưa xác nhận được kết quả gửi pong.")
            await worker
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def _run_with_signals() -> None:
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if os.name != "nt" and task is not None:
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
    await main()


def run() -> int:
    configure_utf8_console()
    try:
        asyncio.run(_run_with_signals())
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Đã dừng bot.")
    except SessionStorageError as error:
        print(error, file=sys.stderr)
        return 1
    except TransportError as error:
        print(
            f"Bot dừng vì lỗi phiên hoặc lưu lượng ({error.reason}).", file=sys.stderr
        )
        return 1
    except Exception as error:
        print(
            f"Bot dừng ({type(error).__name__}). Chạy fbchat doctor.", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
