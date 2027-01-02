"""Bộ định tuyến sự kiện, lệnh và middleware cho MessengerBot."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import get_args

from _messaging._bot_context import BotActionsClient, BotContext
from _messaging._bot_events import BotAttachment, BotEvent, BotMessage, EventKind
from _messaging._event_parser import parse_bridge_event

# Giữ các tên đã có để bot đang import từ _router tiếp tục chạy.
__all__ = [
    "BotActionsClient",
    "BotAttachment",
    "BotContext",
    "BotEvent",
    "BotMessage",
    "BotRouter",
    "ErrorHandler",
    "EventHandler",
    "EventKind",
    "Middleware",
    "NextCallable",
    "Predicate",
    "parse_bridge_event",
    "parse_command",
]

_LOGGER = logging.getLogger(__name__)
_EVENT_KINDS: frozenset[str] = frozenset(get_args(EventKind))
_MAX_COMMAND_LENGTH = 32
_MAX_PREFIX_LENGTH = 4
_MAX_PATTERN_LENGTH = 256

Predicate = Callable[["BotEvent"], bool]
EventHandler = Callable[["BotContext"], Awaitable[None]]
NextCallable = Callable[[], Awaitable[None]]
Middleware = Callable[["BotContext", NextCallable], Awaitable[None]]
ErrorHandler = Callable[["BotContext", BaseException], Awaitable[None]]


def parse_command(
    text: str, *, prefix: str = "/"
) -> tuple[str, tuple[str, ...], str] | None:  # Tách lệnh và giữ cả chuỗi đối số gốc.
    """Tách `(command, args, raw_args)` từ chuỗi tin nhắn theo tiền tố lệnh."""
    if not text or not prefix:
        return None
    stripped = text.strip()
    if not stripped.startswith(prefix):
        return None
    remainder = stripped[len(prefix) :]
    if not remainder or remainder[0].isspace():
        return None
    parts = remainder.split(maxsplit=1)
    command = parts[0].lower()
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    args = tuple(raw_args.split()) if raw_args else ()
    return command, args, raw_args


@dataclass(frozen=True)
class _Route:
    kind: EventKind
    predicate: Predicate
    handler: EventHandler
    stop_on_match: bool = False
    command_prefix: str | None = None


def _validate_command_name(name: str, prefix: str) -> str:  # Chuẩn hóa tên lệnh.
    if not isinstance(name, str):
        raise ValueError("Tên lệnh phải là chuỗi.")
    clean = name.strip()
    if clean.startswith(prefix):
        clean = clean[len(prefix) :]
    clean = clean.strip().lower()
    if (
        not clean
        or len(clean) > _MAX_COMMAND_LENGTH
        or any(ch.isspace() or ord(ch) < 32 for ch in clean)
    ):
        raise ValueError(
            "Tên lệnh phải là từ đơn ngắn gọn, không chứa khoảng trắng hoặc ký tự điều khiển."
        )
    return clean


def _validate_prefix(prefix: str) -> str:  # Kiểm tra ký tự và độ dài tiền tố.
    if (
        not isinstance(prefix, str)
        or not prefix
        or len(prefix) > _MAX_PREFIX_LENGTH
        or any(ch.isspace() or ord(ch) < 32 for ch in prefix)
    ):
        raise ValueError("Tiền tố lệnh phải dài 1–4 ký tự, không chứa khoảng trắng.")
    return prefix


class BotRouter:
    """Bộ định tuyến nhiều handler, command, middleware và sub-router."""

    def __init__(self) -> None:  # Tạo router chưa có bộ xử lý sự kiện.
        self._routes: list[_Route] = []
        self._middlewares: list[Middleware] = []
        self._children: list[BotRouter] = []
        self._error_handler: ErrorHandler | None = None

    @property
    def has_handlers(self) -> bool:  # Kiểm tra cả router con khi tìm handler.
        return bool(self._routes) or any(child.has_handlers for child in self._children)

    def _contains_router(self, candidate: BotRouter) -> bool:  # Tìm router trong cây.
        if candidate is self:
            return True
        return any(child._contains_router(candidate) for child in self._children)

    def include_router(
        self, router: BotRouter
    ) -> BotRouter:  # Gắn router con và chặn tham chiếu vòng.
        """Gắn một sub-router vào router hiện tại, chống vòng lặp tham chiếu."""
        if not isinstance(router, BotRouter):
            raise TypeError("router phải là thể hiện của BotRouter.")
        if router._contains_router(self):
            raise ValueError("Không thể gắn router tạo thành vòng lặp tham chiếu.")
        if router not in self._children:
            self._children.append(router)
        return router

    def use(self, middleware: Middleware) -> Middleware:  # Đăng ký thêm middleware.
        """Đăng ký middleware chạy quanh mọi handler khớp thuộc router này."""
        self._middlewares.append(middleware)
        return middleware

    def on_error(self, handler: ErrorHandler) -> ErrorHandler:  # Gắn hàm báo lỗi.
        """Đăng ký callback xử lý ngoại lệ từ handler hoặc middleware."""
        self._error_handler = handler
        return handler

    def on(
        self,
        kind: EventKind,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Lọc sự kiện khi gắn handler.
        if kind not in _EVENT_KINDS:
            raise ValueError(f"Loại sự kiện không hợp lệ: {kind!r}.")
        predicate = when if when is not None else (lambda _: True)

        def decorator(handler: EventHandler) -> EventHandler:  # Gắn handler với bộ lọc.
            self._routes.append(_Route(kind, predicate, handler, stop_on_match))
            return handler

        return decorator

    def command(
        self,
        name: str,
        *,
        aliases: Iterable[str] = (),
        prefix: str = "/",
        e2ee_only: bool = False,
        regular_only: bool = False,
        allowed_senders: Iterable[str | int] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = True,
    ) -> Callable[[EventHandler], EventHandler]:  # Lọc lệnh theo kênh và người gửi.
        if e2ee_only and regular_only:
            raise ValueError("Không thể bật đồng thời e2ee_only và regular_only.")
        clean_prefix = _validate_prefix(prefix)
        accepted = {_validate_command_name(name, clean_prefix)}
        for alias in aliases:
            accepted.add(_validate_command_name(alias, clean_prefix))
        senders = (
            frozenset(str(sender).strip() for sender in allowed_senders)
            if allowed_senders is not None
            else None
        )

        def matches(event: BotEvent) -> bool:  # Xét lệnh, người gửi và hội thoại.
            if e2ee_only and not event.e2ee:
                return False
            if regular_only and event.e2ee:
                return False
            if senders is not None and event.sender_id not in senders:
                return False
            parsed = parse_command(event.text, prefix=clean_prefix)
            if parsed is None or parsed[0] not in accepted:
                return False
            return True if when is None else when(event)

        def decorator(handler: EventHandler) -> EventHandler:  # Gắn hàm xử lý lệnh.
            self._routes.append(
                _Route(
                    "message",
                    matches,
                    handler,
                    stop_on_match=stop_on_match,
                    command_prefix=clean_prefix,
                )
            )
            return handler

        return decorator

    def on_text(
        self,
        *,
        pattern: str | re.Pattern[str] | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Lọc tin văn bản theo regex nếu có.
        compiled: re.Pattern[str] | None = None
        if isinstance(pattern, str):
            if len(pattern) > _MAX_PATTERN_LENGTH:
                raise ValueError("Biểu thức regex vượt quá độ dài tối đa 256 ký tự.")
            compiled = re.compile(pattern)
        elif isinstance(pattern, re.Pattern):
            compiled = pattern
        elif pattern is not None:
            raise TypeError("pattern phải là str, re.Pattern hoặc None.")

        def matches(event: BotEvent) -> bool:  # Loại tin trống hoặc không khớp mẫu.
            if not event.has_text:
                return False
            if compiled is not None and compiled.search(event.text) is None:
                return False
            return True if when is None else when(event)

        return self.on("message", when=matches, stop_on_match=stop_on_match)

    def on_attachment(
        self,
        *,
        attachment_type: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký nhận tin có tệp đính kèm.
        wanted = attachment_type.strip().lower() if attachment_type else None

        def matches(event: BotEvent) -> bool:  # Tìm tệp đúng loại trong tin nhắn.
            if not event.has_attachments:
                return False
            if wanted is not None and not any(
                att.type == wanted for att in event.attachments
            ):
                return False
            return True if when is None else when(event)

        return self.on("message", when=matches, stop_on_match=stop_on_match)

    def on_reaction(
        self,
        *,
        emoji: str | None = None,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler cảm xúc theo emoji.
        def matches(event: BotEvent) -> bool:  # Kiểm tra emoji và điều kiện bổ sung.
            if emoji is not None and event.emoji != emoji:
                return False
            return True if when is None else when(event)

        return self.on("reaction", when=matches, stop_on_match=stop_on_match)

    def on_edit(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler khi tin bị sửa.
        return self.on("edit", when=when, stop_on_match=stop_on_match)

    def on_unsend(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký handler khi tin bị thu hồi.
        return self.on("unsend", when=when, stop_on_match=stop_on_match)

    def on_typing(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Theo dõi thay đổi trạng thái gõ.
        return self.on("typing", when=when, stop_on_match=stop_on_match)

    def on_read_receipt(
        self,
        *,
        when: Predicate | None = None,
        stop_on_match: bool = False,
    ) -> Callable[[EventHandler], EventHandler]:  # Đăng ký nhận xác nhận đã đọc.
        return self.on("read_receipt", when=when, stop_on_match=stop_on_match)

    async def dispatch(
        self,
        event: BotEvent,
        bot: BotActionsClient,
        *,
        _outer_middlewares: tuple[Middleware, ...] = (),
        _outer_error_handler: ErrorHandler | None = None,
        _handled_commands: set[bytes] | None = None,
    ) -> int:  # Phân phối sự kiện và đếm các route khớp.
        """Phân phối event qua các route khớp và trả về số route đã chạy."""
        matched, _ = await self._dispatch_internal(
            event,
            bot,
            outer_middlewares=_outer_middlewares,
            outer_error_handler=_outer_error_handler,
            handled_commands=_handled_commands,
        )
        return matched

    async def _dispatch_internal(
        self,
        event: BotEvent,
        bot: BotActionsClient,
        *,
        outer_middlewares: tuple[Middleware, ...],
        outer_error_handler: ErrorHandler | None,
        handled_commands: set[bytes] | None,
    ) -> tuple[int, bool]:  # Duyệt cây router và truyền tín hiệu dừng.
        middlewares = outer_middlewares + tuple(self._middlewares)
        error_handler = (
            self._error_handler
            if self._error_handler is not None
            else outer_error_handler
        )
        matched = 0

        for route in self._routes:
            if route.kind != event.kind:
                continue
            try:
                if not route.predicate(event):
                    continue
            except Exception as exc:
                await self._report_error(BotContext(bot, event), exc, error_handler)
                continue
            command = ""
            args: tuple[str, ...] = ()
            raw_args = ""
            if route.command_prefix is not None:
                parsed = parse_command(event.text, prefix=route.command_prefix)
                if parsed is not None:
                    command, args, raw_args = parsed
            ctx = BotContext(
                bot=bot,
                event=event,
                command=command,
                args=args,
                raw_args=raw_args,
            )
            await self._invoke_chain(
                ctx, route, middlewares, error_handler, handled_commands
            )
            matched += 1
            if route.stop_on_match:
                return matched, True

        for child in self._children:
            child_matched, stopped = await child._dispatch_internal(
                event,
                bot,
                outer_middlewares=middlewares,
                outer_error_handler=error_handler,
                handled_commands=handled_commands,
            )
            matched += child_matched
            if stopped:
                return matched, True

        return matched, False

    @staticmethod
    async def _invoke_chain(
        ctx: BotContext,
        route: _Route,
        middlewares: tuple[Middleware, ...],
        error_handler: ErrorHandler | None,
        handled_commands: set[bytes] | None,
    ) -> None:  # Chạy chuỗi middleware và bỏ qua lệnh trùng.
        key = None
        if handled_commands is not None and ctx.command:
            key = hashlib.sha256(
                repr((id(route), ctx.command, ctx.raw_args)).encode("utf-8")
            ).digest()
            if key in handled_commands:
                return

        async def terminal() -> None:  # Ghi nhận lệnh rồi gọi handler.
            # Chỉ ghi nhận lệnh sau khi predicate và middleware cho phép chạy.
            if handled_commands is not None and key is not None:
                handled_commands.add(key)
            await route.handler(ctx)

        next_call: NextCallable = terminal
        for middleware in reversed(middlewares):
            current_mw = middleware
            downstream = next_call

            async def wrapped(
                mw: Middleware = current_mw,
                nxt: NextCallable = downstream,
            ) -> None:  # Gắn middleware với bước kế tiếp.
                called = False

                async def guarded_next() -> None:  # Chặn lần gọi next() thứ hai.
                    nonlocal called
                    if called:
                        raise RuntimeError(
                            "Middleware không được gọi next() nhiều lần."
                        )
                    called = True
                    await nxt()

                await mw(ctx, guarded_next)

            next_call = wrapped

        try:
            await next_call()
        except Exception as exc:
            await BotRouter._report_error(ctx, exc, error_handler)

    @staticmethod
    async def _report_error(
        ctx: BotContext, exc: Exception, error_handler: ErrorHandler | None
    ) -> None:  # Chuyển lỗi cho callback hoặc ghi cảnh báo.
        if error_handler is not None:
            try:
                await error_handler(ctx, exc)
                return
            except Exception:
                _LOGGER.warning("Bot error handler failed for %s", ctx.event.kind)
        _LOGGER.warning("Bot event handler failed for %s", ctx.event.kind)
