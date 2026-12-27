"""Request cookies must stay local to the first hop and the current call."""

import asyncio
from copy import deepcopy
from functools import partial

import httpx
import pytest

from _core import _http

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.filterwarnings("error::DeprecationWarning"),
]


@pytest.mark.parametrize("blocking", [False, True])
async def test_injected_client_merges_scoped_cookies_without_persisting_them(blocking):
    seen = []

    def respond(request):
        assert request.headers["x-request"] == "test"
        # Equal-path cookies may change order across Python versions.
        seen.append(sorted(request.headers["cookie"].split("; ")))
        return httpx.Response(200)

    jar = httpx.Cookies()
    jar.set("locale", "vi", domain="example.test", path="/api")
    jar.set("hidden", "other", domain="example.test", path="/private")
    jar.set("session", "default")
    settings = {
        "transport": httpx.MockTransport(respond),
        "base_url": "https://example.test/api/",
        "cookies": jar,
    }
    options = {
        "url": "items",
        "headers": {"x-request": "test"},
        "cookies": {"session": "first", "extra": "a=b"},
    }
    original = deepcopy(options)
    second = {**options, "cookies": {"session": "second"}}
    explicit = {**options, "headers": {**options["headers"], "CoOkIe": "manual=1"}}
    requests = (options, second, explicit, {**options, "cookies": {}})
    if blocking:
        with httpx.Client(**settings) as client:
            for request in requests:
                await asyncio.to_thread(_http.get_blocking, request, client=client)
    else:
        async with httpx.AsyncClient(**settings) as client:
            for request in requests:
                await _http.get_async(request, client=client)
    assert options == original
    assert client.cookies["session"] == "default"
    assert "extra" not in client.cookies
    assert seen == [
        ["extra=a=b", "locale=vi", "session=first"],
        ["locale=vi", "session=second"],
        ["manual=1"],
        ["locale=vi", "session=default"],
    ]


async def test_expired_request_cookie_does_not_restore_the_client_default():
    def mark_authenticated(request):
        request.headers["x-auth"] = "client"
        return request

    jar = httpx.Cookies()
    jar.set("session", "expired", domain="example.test")
    for cookie in jar.jar:
        cookie.expires = 1
    options = {"url": "https://example.test/", "cookies": jar, "auth": None}
    transport = httpx.MockTransport(lambda _: httpx.Response(200))
    async with httpx.AsyncClient(
        transport=transport, auth=mark_authenticated
    ) as client:
        client.cookies.set("session", "default", domain="example.test")
        first = await _http.get_async(options, client=client)
        second = await _http.get_async({"url": options["url"]}, client=client)
    assert "cookie" not in first.request.headers
    assert "x-auth" not in first.request.headers
    assert second.request.headers["cookie"] == "session=default"
    assert second.request.headers["x-auth"] == "client"
    assert "auth" in options and options["auth"] is None


@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("owned", [False, True])
async def test_post_cookies_do_not_follow_cross_origin_redirects(
    monkeypatch, blocking, owned
):
    seen = []

    def respond(request):
        seen.append((request.url.host, request.headers.get("cookie")))
        if request.url.host == "example.test":
            return httpx.Response(302, headers={"location": "https://other.test/"})
        return httpx.Response(200)

    options = {
        "url": "https://example.test/",
        "cookies": {"session": "local"},
        "follow_redirects": True,
    }
    transport = httpx.MockTransport(respond)
    if owned:
        name = "Client" if blocking else "AsyncClient"
        monkeypatch.setattr(
            httpx, name, partial(getattr(httpx, name), transport=transport)
        )
        if blocking:
            await asyncio.to_thread(_http.post_blocking, options)
        else:
            await _http.post_async(options)
    elif blocking:
        with httpx.Client(transport=transport) as client:
            await asyncio.to_thread(_http.post_blocking, options, client=client)
    else:
        async with httpx.AsyncClient(transport=transport) as client:
            await _http.post_async(options, client=client)
    assert seen == [("example.test", "session=local"), ("other.test", None)]
