from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis

from _core import _traffic, _transport
from _core._http import get_async
from _core._session import dataGetHome
from _core._storage import (
    EncryptedFileSessionStorage,
    RedisSessionStorage,
    SessionStorageError,
)
from _core._transport import AccountTransport
from _core._traffic import SendRateLimit, TransportError
from _features._thread import _all_thread_data
from _messaging import _changeTheme, _createNotes
from _messaging._listening_e2ee import _BridgeProcess
from _messaging._send import api as SendAPI
from _messaging._send_e2ee import api as E2EESendAPI

COOKIE_A = "c_user=101; xs=fixture-a;"
COOKIE_B = "c_user=202; xs=fixture-b;"


def home(actor: str = "101", token: str = "old-token") -> httpx.Response:
    return httpx.Response(
        200,
        text=(
            f'DTSGInitialData",[],{{"token":"{token}"}} jazoest=22421"'
            f' sessionId":"fixture" "actorID":"{actor}" client_revision":123456,'
        ),
    )


def use_mock_http(monkeypatch, handler):
    original = httpx.AsyncClient
    instances = []
    settings = []

    def client(**options):
        settings.append(options.copy())
        options.pop("proxy", None)
        result = original(transport=httpx.MockTransport(handler), **options)
        instances.append(result)
        return result

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return instances, settings


@pytest.mark.asyncio
async def test_account_normalizes_stored_cookie_before_bootstrap_and_reuse(
    tmp_path, monkeypatch
):
    store = EncryptedFileSessionStorage(
        tmp_path / "session.enc", key=Fernet.generate_key()
    )
    store.save(" " + COOKIE_A + " \t")
    seen = []

    def handle(request):
        seen.append(request.headers["cookie"])
        if request.url.path == "/":
            return home()
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid"}]}}
        )

    use_mock_http(monkeypatch, handle)
    async with AccountTransport(http2=False):
        session = await dataGetHome(storage=store)
        assert (await SendAPI().send(session, "fixture", 900))["success"] == 1
        assert session["cookieFacebook"] == COOKIE_A
        assert store.load() == COOKIE_A
        assert seen == [COOKIE_A, COOKIE_A]


@pytest.mark.asyncio
async def test_account_scope_pools_http_and_separates_cookies(monkeypatch):
    seen = []

    def handle(request):
        cookie = request.headers["cookie"]
        seen.append(cookie)
        actor = "101" if cookie == COOKIE_A else "202"
        if request.url.path == "/":
            response = home(actor=actor)
            response.headers["Set-Cookie"] = "xs=ignored-jar-cookie; Secure; Path=/"
            return response
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid"}]}}
        )

    clients, settings = use_mock_http(monkeypatch, handle)
    active = asyncio.Event()
    finished = asyncio.Event()

    async def closed_child():
        await finished.wait()
        with pytest.raises(TransportError) as closed:
            await get_async(
                {"url": "https://www.facebook.com/", "headers": {"Cookie": COOKIE_A}}
            )
        assert closed.value.reason == "account_closed"

    async def first():
        async with AccountTransport(proxy="socks5://127.0.0.1:1080"):
            a = await dataGetHome(COOKIE_A)
            with pytest.raises(ValueError, match="một phiên"):
                await dataGetHome(COOKIE_B)
            pending = asyncio.create_task(closed_child())
            active.set()
            await SendAPI().send(a, "fixture", 900)
            await SendAPI().send(a, "fixture", 900)
        finished.set()
        await pending

    async def second():
        await active.wait()
        async with AccountTransport(proxy="127.0.0.1:3128"):
            b = await dataGetHome(COOKIE_B)
            await SendAPI().send(b, "fixture", 900)

    await asyncio.gather(first(), second())
    assert len(clients) == 2 and all(client.is_closed for client in clients)
    assert all(option["http2"] and not option["trust_env"] for option in settings)
    assert [option["proxy"].rstrip("/") for option in settings] == [
        "socks5://127.0.0.1:1080",
        "http://127.0.0.1:3128",
    ]
    assert seen.count(COOKIE_A) == 3 and seen.count(COOKIE_B) == 2


@pytest.mark.asyncio
async def test_theme_and_note_queries_share_account_proxy_and_client(monkeypatch):
    proxy = "http://127.0.0.1:3128"
    queries = []

    def handle(request):
        if request.url.path == "/":
            return home()
        assert request.url.path == "/api/graphql/"
        assert request.headers["cookie"] == COOKIE_A
        query = parse_qs(request.content.decode())["fb_api_req_friendly_name"][0]
        queries.append(query)
        if query == _changeTheme.THEME_LIST_FRIENDLY_NAME:
            return httpx.Response(200, json={"data": {"messenger_thread_themes": []}})
        assert query == "MWInboxTrayNoteCreationDialogQuery"
        viewer = {
            "notes_management_info": {"has_notes": False},
            "actor": {"msgr_user_rich_status": None},
        }
        return httpx.Response(200, json={"data": {"viewer": viewer}})

    clients, settings = use_mock_http(monkeypatch, handle)
    async with AccountTransport(proxy=proxy):
        session = await dataGetHome(COOKIE_A)
        assert (await _changeTheme.listThemes(session, proxy=proxy))["data"] == []
        assert (await _createNotes.checkNote(session))["data"] == {"has_notes": False}
        themes = await asyncio.to_thread(_changeTheme._listThemes_blocking, session)
        note = await asyncio.to_thread(_createNotes._checkNote_blocking, session)
        assert themes["data"] == []
        assert note["data"] is None
        with pytest.raises(ValueError, match="AccountTransport"):
            await _changeTheme.listThemes(session, proxy="127.0.0.1:3129")
    assert len(queries) == 4
    assert len(clients) == 1 and clients[0].is_closed
    assert settings[0]["proxy"].rstrip("/") == proxy


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["http", "socks5"])
async def test_account_proxy_reaches_the_configured_loopback_server(scheme):
    targets = []

    async def reject_tunnel(reader, writer):
        try:
            if scheme == "http":
                request = await reader.readuntil(b"\r\n\r\n")
                method, address, _ = request.split(b"\r\n", 1)[0].split()
                targets.append((method, address))
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            else:
                version, methods = await reader.readexactly(2)
                assert version == 5 and 0 in await reader.readexactly(methods)
                writer.write(b"\x05\x00")
                await writer.drain()
                version, command, _, atyp, size = await reader.readexactly(5)
                assert (version, command, atyp) == (5, 1, 3)
                host = await reader.readexactly(size)
                port = int.from_bytes(await reader.readexactly(2), "big")
                targets.append((b"CONNECT", host + f":{port}".encode()))
                writer.write(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(reject_tunnel, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server, AccountTransport(proxy=f"{scheme}://127.0.0.1:{port}"):
        with pytest.raises(TransportError) as unavailable:
            await asyncio.wait_for(dataGetHome(COOKIE_A), timeout=5)
        assert unavailable.value.reason == "session_refresh_failed"
    assert targets == [(b"CONNECT", b"www.facebook.com:443")]


@pytest.mark.asyncio
async def test_legacy_proxy_goes_to_the_owned_client(monkeypatch):
    _, settings = use_mock_http(monkeypatch, lambda _: httpx.Response(200))
    args = {
        "url": "https://example.test/",
        "proxies": {"http": "127.0.0.1:3128", "https://": "socks5://127.0.0.1:1080"},
    }
    assert (await get_async(args)).status_code == 200
    assert settings[0]["proxy"].rstrip("/") == "socks5://127.0.0.1:1080"
    assert settings[0]["trust_env"] is False
    assert "proxies" in args
    async with httpx.AsyncClient() as injected:
        with pytest.raises(ValueError, match="proxy"):
            await get_async(args, client=injected)


@pytest.mark.asyncio
async def test_concurrent_expiry_refreshes_once_and_never_replays_sends(
    monkeypatch, tmp_path
):
    store = EncryptedFileSessionStorage(
        tmp_path / "session.enc", key=Fernet.generate_key()
    )
    home_count = 0
    sent_tokens = []
    both_sent = asyncio.Event()
    refreshing = asyncio.Event()
    release_refresh = asyncio.Event()

    async def handle(request):
        nonlocal home_count
        if request.url.path == "/":
            home_count += 1
            if home_count == 1:
                return home()
            refreshing.set()
            await asyncio.wait_for(release_refresh.wait(), timeout=5)
            return home(token="fresh-token")
        token = parse_qs(request.content.decode())["fb_dtsg"][0]
        sent_tokens.append(token)
        if token == "old-token":
            if len(sent_tokens) == 2:
                both_sent.set()
            await asyncio.wait_for(both_sent.wait(), timeout=2)
            return httpx.Response(403, json={"error": {"code": "FB_DTSG_EXPIRED"}})
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid"}]}}
        )

    use_mock_http(monkeypatch, handle)
    async with AccountTransport():
        session = await dataGetHome(COOKIE_A, storage=store)
        in_flight = asyncio.gather(
            SendAPI().send(session, "fixture A", 900),
            SendAPI().send(session, "fixture B", 901),
            return_exceptions=True,
        )
        await asyncio.wait_for(refreshing.wait(), timeout=5)
        next_send = asyncio.create_task(SendAPI().send(session, "fixture C", 900))
        await asyncio.sleep(0)
        release_refresh.set()
        results = await in_flight
        assert all(
            isinstance(error, TransportError)
            and error.reason == "session_token_expired"
            and error.session_refreshed
            for error in results
        )
        assert home_count == 2
        assert (await next_send)["success"] == 1
        assert session["fb_dtsg"] == store.load_session()["fb_dtsg"] == "fresh-token"
    assert sent_tokens == ["old-token", "old-token", "fresh-token"]


@pytest.mark.asyncio
async def test_refresh_replays_the_known_read_only_batch_in_worker(monkeypatch):
    reads = []

    def handle(request):
        if request.url.path == "/":
            return home(token="fresh-token" if reads else "old-token")
        reads.append(parse_qs(request.content.decode())["fb_dtsg"][0])
        if len(reads) == 1:
            return httpx.Response(
                200,
                text=(
                    'for (;;);{"o0":{"errors":[{"extensions":'
                    '{"code":"INVALID_CSRF_TOKEN"}}]}}\n'
                    '{"error_results":1,"successful_results":0}'
                ),
            )
        return httpx.Response(
            200,
            json={
                "o0": {"data": {"viewer": {"message_threads": {"sync_sequence_id": 8}}}}
            },
        )

    use_mock_http(monkeypatch, handle)
    async with AccountTransport():
        session = await dataGetHome(COOKIE_A)
        fetched = await asyncio.to_thread(_all_thread_data.func_blocking, session)
    assert fetched["last_seq_id"] == 8
    assert reads == ["old-token", "fresh-token"]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.parametrize("same_tick", [False, True], ids=["real-clock", "same-tick"])
async def test_rejected_refresh_reports_cooldown_without_third_read(
    monkeypatch, blocking, same_tick
):
    if same_tick:
        # Hai lần đọc cùng một mốc có thể cho (226.1 + 30) - 226.1 > 30.
        monkeypatch.setattr(
            _transport, "time", SimpleNamespace(monotonic=lambda: 226.1)
        )

    reads = []
    homes = []
    delayed_send = asyncio.Event()
    release = asyncio.Event()

    async def handle(request):
        if request.url.path == "/":
            homes.append(request.url.path)
            return home(token="old-token" if len(homes) == 1 else "fresh-token")
        token = parse_qs(request.content.decode())["fb_dtsg"][0]
        if request.url.path == "/messaging/send/":
            assert token == "old-token"
            delayed_send.set()
            await asyncio.wait_for(release.wait(), 3)
        else:
            reads.append(token)
        return httpx.Response(
            200,
            json=(
                {"o0": {"errors": [{"extensions": {"code": "INVALID_CSRF_TOKEN"}}]}}
                if request.url.path == "/api/graphqlbatch/"
                else {"error": {"code": "FB_DTSG_EXPIRED"}}
            ),
        )

    use_mock_http(monkeypatch, handle)
    async with AccountTransport():
        session = await dataGetHome(COOKIE_A)
        pending = asyncio.create_task(SendAPI().send(session, "fixture", 900))
        try:
            await asyncio.wait_for(delayed_send.wait(), 2)
            with pytest.raises(TransportError) as rejected:
                if blocking:
                    await asyncio.to_thread(_all_thread_data.func_blocking, session)
                else:
                    await _all_thread_data.func(session)
        finally:
            release.set()
            (delayed,) = await asyncio.gather(pending, return_exceptions=True)
        assert reads == ["old-token", "fresh-token"]
        assert len(homes) == 2
        assert isinstance(delayed, TransportError)
        for error in (rejected.value, delayed):
            assert error.reason == "session_token_expired"
            assert not error.session_refreshed
            assert 0 < error.retry_after <= 30

        with pytest.raises(TransportError) as blocked:
            await SendAPI().send(session, "fixture", 901)
        assert blocked.value.reason == "session_refresh_failed"
        assert 0 < blocked.value.retry_after <= rejected.value.retry_after
        if same_tick:
            assert blocked.value.retry_after == 30
        assert len(homes) == 2


@pytest.mark.asyncio
async def test_send_queued_behind_refresh_never_uses_a_rejected_token(monkeypatch):
    refreshing = asyncio.Event()
    release = asyncio.Event()
    paths = []

    async def handle(request):
        paths.append(request.url.path)
        if len(paths) == 1:
            return home()
        if request.url.path == "/":
            refreshing.set()
            await asyncio.wait_for(release.wait(), 3)
            return home(token="new-token")
        if request.url.path == "/api/graphqlbatch/":
            return httpx.Response(403, json={"error": {"code": "FB_DTSG_EXPIRED"}})
        return httpx.Response(200, json={"payload": {"actions": [{"message_id": "m"}]}})

    use_mock_http(monkeypatch, handle)
    async with AccountTransport():
        session = await dataGetHome(COOKIE_A)
        batch = asyncio.create_task(_all_thread_data.func(session))
        await asyncio.wait_for(refreshing.wait(), 2)
        queued = asyncio.create_task(SendAPI().send(session, "fixture", 900))
        await asyncio.sleep(0)
        release.set()
        rejected, blocked = await asyncio.gather(batch, queued, return_exceptions=True)
    assert paths == ["/", "/api/graphqlbatch/", "/", "/api/graphqlbatch/"]
    assert isinstance(rejected, TransportError) and not rejected.session_refreshed
    assert isinstance(blocked, TransportError)
    assert blocked.reason == "session_refresh_failed"
    assert 0 < blocked.retry_after <= rejected.retry_after


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [302, 200])
async def test_checkpoint_blocks_requests_and_refresh(monkeypatch, status_code):
    paths = []

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/":
            return home()
        if status_code == 200:
            return httpx.Response(
                200, text='<html><form action="/checkpoint/"></form></html>'
            )
        return httpx.Response(
            302,
            headers={"Location": "/checkpoint/"},
            json={"error": {"code": "FB_DTSG_EXPIRED"}},
        )

    use_mock_http(monkeypatch, handle)
    async with AccountTransport():
        session = await dataGetHome(COOKIE_A)
        for _ in range(2):
            with pytest.raises(TransportError) as blocked:
                await SendAPI().send(session, "fixture", 900)
            assert blocked.value.reason == "auth_required"
    assert paths == ["/", "/messaging/send/"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "retry_after"),
    [(429, "120"), (429, "Thu, 01 Jan 1970 00:02:00 GMT"), (503, "120")],
)
async def test_retry_after_and_per_thread_budget_on_http_and_bridge(
    monkeypatch, status_code, retry_after
):
    now = [100.0]
    monkeypatch.setattr(
        _traffic, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 0)
    )
    attempts = []

    def handle(request):
        if request.url.path == "/":
            return home()
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx.Response(status_code, headers={"Retry-After": retry_after})
        return httpx.Response(
            200, json={"payload": {"actions": [{"message_id": "mid"}]}}
        )

    use_mock_http(monkeypatch, handle)
    command = (
        sys.executable,
        "-u",
        "-c",
        "import json,sys\nfor line in sys.stdin:\n"
        " r=json.loads(line)\n"
        " print(json.dumps({'id':r['id'],'ok':True,'data':{}}),flush=True)\n"
        " if r['method']=='disconnect': break\n",
    )
    async with AccountTransport(rate_limit=SendRateLimit(per_thread_burst=1)):
        session = await dataGetHome(COOKIE_A)
        bridge = _BridgeProcess(Path(sys.executable), command=command)
        try:
            with pytest.raises(TransportError) as server_limit:
                await SendAPI().send(session, "fixture", 900)
            assert server_limit.value.reason == "rate_limited"
            assert server_limit.value.retry_after == 120
            now[0] += 119
            sender = E2EESendAPI(listener=SimpleNamespace(_bridge=bridge))
            blocked_send = await asyncio.to_thread(sender.send, "901", "fixture")
            assert blocked_send["error"] == 1
            assert blocked_send["payload"]["error-code"] == "rate_limited"
            assert blocked_send["payload"]["retry_after"] == 1
            await bridge.call("connect")

            now[0] += 1
            await bridge.call("sendE2EEMessage", {"chatJid": "901@msgr"})
            now[0] += 0.5
            with pytest.raises(TransportError) as thread_limit:
                await SendAPI().send(session, "fixture", 901)
            assert thread_limit.value.reason == "local_rate_limited"
            assert thread_limit.value.retry_after == 0.5
            await SendAPI().send(session, "fixture", 902)

            bridge._enqueue_event(
                {"type": "disconnected", "data": {"failureCode": "checkpoint_required"}}
            )
            with pytest.raises(TransportError) as blocked:
                await SendAPI().send(session, "fixture", 903)
            assert blocked.value.reason == "auth_required"
        finally:
            await asyncio.to_thread(bridge.close)
    assert len(attempts) == 2


def test_encrypted_file_rejects_tampering_wrong_key_and_plaintext(tmp_path):
    path = tmp_path / "session.enc"
    store = EncryptedFileSessionStorage(path, key=Fernet.generate_key())
    store.save_session({"cookieFacebook": COOKIE_A, "fb_dtsg": "fixture-token"})
    ciphertext = path.read_bytes()
    assert COOKIE_A.encode() not in ciphertext and b"fixture-token" not in ciphertext
    assert store.load() == COOKIE_A

    wrong_key = EncryptedFileSessionStorage(path, key=Fernet.generate_key())
    with pytest.raises(SessionStorageError, match="giải mã"):
        wrong_key.load()
    path.write_bytes(ciphertext[:20])
    with pytest.raises(SessionStorageError, match="giải mã"):
        store.load()
    plaintext = json.dumps({"cookies": COOKIE_A})
    path.write_text(plaintext, encoding="utf-8")
    with pytest.raises(SessionStorageError, match="giải mã"):
        store.load()
    with pytest.raises(SessionStorageError, match="giải mã"):
        store.save(COOKIE_B)
    assert path.read_text(encoding="utf-8") == plaintext
    store.clear()
    assert store.load() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(None, id="refresh"),
        pytest.param(COOKIE_A, id="writer-trimmed-cookie"),
        pytest.param("c_user=101; xs=rotated;", id="writer-rotated-cookie"),
    ],
)
async def test_redis_home_compares_raw_cookie_before_saving_session(
    monkeypatch, replacement
):
    fake = FakeServer()
    key = Fernet.generate_key()
    raw_cookie = COOKIE_A + " \t"
    async with FakeRedis(server=fake) as first, FakeRedis(server=fake) as second:
        store = RedisSessionStorage(first, name="fixture-account", key=key)
        writer = RedisSessionStorage(second, name="fixture-account", key=key)
        await store.asave_session({"cookieFacebook": raw_cookie, "fb_dtsg": "old"})
        assert await writer.load() == raw_cookie

        async def handle(request):
            assert request.headers["cookie"] == COOKIE_A
            if replacement is not None:
                # Another client writes between the initial read and the HTTP response.
                await writer.asave_session(
                    {"cookieFacebook": replacement, "fb_dtsg": "writer-token"}
                )
            return home(token="fresh-token")

        use_mock_http(monkeypatch, handle)
        if replacement is None:
            session = await dataGetHome(storage=store)
            assert session["cookieFacebook"] == COOKIE_A
            assert session["fb_dtsg"] == "fresh-token"
            saved = await writer.load_session()
            assert saved["cookieFacebook"] == COOKIE_A
            assert saved["fb_dtsg"] == "fresh-token"
        else:
            with pytest.raises(SessionStorageError, match="Cookie trong kho đã đổi"):
                await dataGetHome(storage=store)
            assert await store.load_session() == {
                "cookieFacebook": replacement,
                "fb_dtsg": "writer-token",
            }


@pytest.mark.asyncio
async def test_redis_token_refresh_uses_normalized_cookie_after_bootstrap(monkeypatch):
    tokens = iter(("old-token", "fresh-token"))

    def handle(request):
        assert request.headers["cookie"] == COOKIE_A
        if request.url.path == "/":
            return home(token=next(tokens))
        return httpx.Response(403, json={"error": {"code": "FB_DTSG_EXPIRED"}})

    use_mock_http(monkeypatch, handle)
    async with FakeRedis() as redis, AccountTransport(http2=False):
        store = RedisSessionStorage(
            redis, name="fixture-account", key=Fernet.generate_key()
        )
        await store.save(COOKIE_A + " \t")
        session = await dataGetHome(storage=store)
        assert await store.load() == COOKIE_A
        assert session["fb_dtsg"] == "old-token"

        with pytest.raises(TransportError) as expired:
            await SendAPI().send(session, "fixture", 900)
        assert expired.value.reason == "session_token_expired"
        assert expired.value.session_refreshed
        saved = await store.load_session()
        assert saved["cookieFacebook"] == session["cookieFacebook"] == COOKIE_A
        assert saved["fb_dtsg"] == session["fb_dtsg"] == "fresh-token"


@pytest.mark.asyncio
async def test_redis_storage_shares_encrypted_snapshot_and_protects_cookie_rotation():
    fake = FakeServer()
    key = Fernet.generate_key()
    name = "fbchat-v2:session:fixture-account"
    async with FakeRedis(server=fake) as first, FakeRedis(server=fake) as second:
        writer = RedisSessionStorage(
            first, name="fixture-account", key=key, ttl_seconds=30
        )
        other = RedisSessionStorage(
            second, name="fixture-account", key=key, ttl_seconds=30
        )
        await writer.save(COOKIE_A)
        assert await other.load() == COOKIE_A
        await other.asave_session(
            {"cookieFacebook": COOKIE_A, "fb_dtsg": "fixture-token"},
            expected_cookie=COOKIE_A,
        )
        raw = await first.get(name)
        assert COOKIE_A.encode() not in raw and b"fixture-token" not in raw
        assert 0 < await first.ttl(name) <= 30
        assert (await writer.load_session())["fb_dtsg"] == "fixture-token"

        await writer.save("c_user=101; xs=rotated;")
        with pytest.raises(SessionStorageError, match="Cookie trong kho đã đổi"):
            await other.asave_session(
                {"cookieFacebook": COOKIE_A}, expected_cookie=COOKIE_A
            )
        assert await writer.load() == "c_user=101; xs=rotated;"
        await writer.clear()
        with pytest.raises(SessionStorageError, match="hết hạn"):
            await other.asave_session(
                {"cookieFacebook": COOKIE_A}, expected_cookie=COOKIE_A
            )
        assert await writer.load() is None
