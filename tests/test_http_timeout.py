"""Transport-level timeout precedence for caller-owned and managed clients."""

import asyncio

import httpx
import pytest

from _core import _http
from _core._utils import mainRequests
from _features._thread import _all_thread_data


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("override", ["inherit", None, 9.0])
async def test_injected_timeout_respects_request_precedence(blocking, method, override):
    seen = []

    def respond(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200)

    options = {"url": "https://example.test/"}
    if override != "inherit":
        options["timeout"] = override
    client_timeout = httpx.Timeout(30.0, connect=10, pool=5)
    kwargs = {"transport": httpx.MockTransport(respond), "timeout": client_timeout}
    if blocking:
        with httpx.Client(**kwargs) as client:
            call = _http.get_blocking if method == "GET" else _http.post_blocking
            await asyncio.to_thread(call, options, client=client)
    else:
        async with httpx.AsyncClient(**kwargs) as client:
            call = _http.get_async if method == "GET" else _http.post_async
            await call(options, client=client)
    expected = client_timeout if override == "inherit" else httpx.Timeout(override)
    assert seen == [expected.as_dict()]
    assert client.timeout == client_timeout


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
async def test_batch_retries_keep_injected_phase_limits(mock_dataFB, blocking):
    seen = []

    def timeout(request):
        seen.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("fixture", request=request)

    limit = httpx.Timeout(30.0, connect=10.0, write=8.0, pool=2.0)
    options = {"transport": httpx.MockTransport(timeout), "timeout": limit}
    with pytest.raises(httpx.ReadTimeout):
        if blocking:
            with httpx.Client(**options) as client:
                await asyncio.to_thread(
                    _all_thread_data.func_blocking, mock_dataFB, client=client
                )
        else:
            async with httpx.AsyncClient(**options) as client:
                await _all_thread_data.func(mock_dataFB, client=client)
    assert seen == [limit.as_dict()] * 3


@pytest.mark.asyncio
async def test_main_requests_uses_owned_defaults_or_callers_timeout(monkeypatch):
    seen = []

    def respond(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200)

    original = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=transport, **kw)
    )
    options = mainRequests("https://example.test/", {}, "")
    async with original(transport=transport, timeout=None) as client:
        await _http.post_async(options, client=client)
    await _http.post_async(options)
    assert seen == [httpx.Timeout(None).as_dict(), httpx.Timeout(60).as_dict()]
