"""Loopback SOCKS5 peer checks for HTTP clients owned by the library."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from aiohttp import web
from aiohttp.test_utils import TestServer
import httpx
import pytest

from _core._http import get_async, get_blocking
from _core._session import dataGetHome
from _core._traffic import TransportError
from _core._transport import AccountTransport
from fbchat_v2 import cli


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in tuple(os.environ):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}:
            monkeypatch.delenv(key)


@asynccontextmanager
async def socks_peer(request):
    connected = asyncio.get_running_loop().create_future()

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connected.set_result((reader, writer))

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        task = asyncio.create_task(request(f"socks5://127.0.0.1:{port}"))
        try:
            reader, writer = await asyncio.wait_for(connected, 5)
            try:
                greeting = await asyncio.wait_for(reader.readexactly(3), 5)
                assert greeting == b"\x05\x01\x00"
                yield task, reader, writer
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["blocking", "async", "account", "cli", "cancel", "env-blocking", "env-async"],
)
async def test_failed_socks_handshake_closes_the_stream(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []

    def trace(name: str, info: dict) -> None:
        events.append(name)

    async def async_trace(name: str, info: dict) -> None:
        trace(name, info)

    async def request(proxy: str) -> None:
        if mode == "account":
            async with AccountTransport(proxy=proxy):
                await dataGetHome("c_user=101; xs=fixture;")
        elif mode == "cli":
            await cli._probe_meta(proxy)
        else:
            blocking = mode in {"blocking", "env-blocking"}
            callback = trace if blocking else async_trace
            options = {"url": "https://127.0.0.1:9/", "extensions": {"trace": callback}}
            if mode.startswith("env-"):
                _clear_proxy_env(monkeypatch)
                monkeypatch.setenv("ALL_PROXY" if blocking else "https_proxy", proxy)
            else:
                options["proxy"] = proxy
            if blocking:
                await asyncio.to_thread(get_blocking, options)
            else:
                await get_async(options)

    async with socks_peer(request) as (task, reader, writer):
        if mode == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            writer.write(b"\x05\xff")  # No acceptable authentication method.
            await writer.drain()
            with pytest.raises(
                TransportError if mode == "account" else httpx.ProxyError
            ):
                await asyncio.wait_for(task, 5)

        # Keep the task and peer alive so GC cannot hide a missing close.
        assert await asyncio.wait_for(reader.read(1), 1) == b""
        if mode not in {"account", "cli"}:
            assert events.count("socks.setup_socks5_connection.failed") == 1


def test_blocking_socks_rejects_async_trace_before_connecting() -> None:
    async def trace(name, info):
        pytest.fail("The blocking client cannot run an async trace")

    with pytest.raises(TypeError, match="synchronous trace"):
        get_blocking(
            {
                "url": "https://example.test/",
                "proxy": "socks5://127.0.0.1:9",
                "extensions": {"trace": trace},
            }
        )


@pytest.mark.asyncio
async def test_socks_in_environment_respects_no_proxy(monkeypatch) -> None:
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("http_proxy", "socks5://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    events = []

    async def trace(name, info):
        events.append(name)

    async def respond(request):
        return web.Response(status=204)

    app = web.Application()
    app.router.add_get("/", respond)
    async with TestServer(app) as server:
        options = {"url": str(server.make_url("/")), "extensions": {"trace": trace}}
        assert (await get_async(options)).status_code == 204
        assert options["extensions"]["trace"] is trace
        assert events.count("connection.connect_tcp.complete") == 1
        assert not any(name.startswith("socks.") for name in events)


async def accept_tunnel(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int
) -> None:
    writer.write(b"\x05\x00")
    await writer.drain()
    connect = b"\x05\x01\x00\x03\x0cexample.test" + port.to_bytes(2, "big")
    assert await asyncio.wait_for(reader.readexactly(len(connect)), 5) == connect
    writer.write(b"\x05\x00\x00\x01" + bytes(6))
    await writer.drain()


@pytest.mark.asyncio
async def test_cancel_during_tls_after_socks_acceptance_closes_the_tunnel() -> None:
    async def request(proxy: str) -> httpx.Response:
        return await get_async({"url": "https://example.test/", "proxy": proxy})

    async with socks_peer(request) as (task, reader, writer):
        await accept_tunnel(reader, writer, 443)
        assert await asyncio.wait_for(reader.read(4096), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Drain any buffered TLS handshake bytes and require EOF.
        await asyncio.wait_for(reader.read(), 1)
        assert reader.at_eof()


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [False, True])
async def test_socks_stream_handoff_respects_the_callers_trace(interrupt: bool) -> None:
    async def trace(name: str, info: dict) -> None:
        if interrupt and name == "socks.setup_socks5_connection.complete":
            raise RuntimeError("trace interrupted")

    async def request(proxy: str) -> httpx.Response:
        return await get_async(
            {
                "url": "http://example.test/",
                "proxy": proxy,
                "extensions": {"trace": trace},
            }
        )

    async with socks_peer(request) as (task, reader, writer):
        await accept_tunnel(reader, writer, 80)
        if interrupt:
            with pytest.raises(RuntimeError, match="trace interrupted"):
                await asyncio.wait_for(task, 5)
            assert await asyncio.wait_for(reader.read(1), 1) == b""
        else:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            assert header.startswith(b"GET / HTTP/1.1\r\n")
            writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")
            await writer.drain()
            assert (await asyncio.wait_for(task, 5)).status_code == 204
