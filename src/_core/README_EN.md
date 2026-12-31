# `_core` - Async foundation layer

> Session management, HTTP transport, cookie storage, and login for `fbchat-v2`.

[![Tiếng Việt](https://img.shields.io/badge/Ti%E1%BA%BFng%20Vi%E1%BB%87t-0b8ecf?style=flat-square)](README.md)
[![DOCS](https://img.shields.io/badge/DOCS-2563eb?style=flat-square)](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md)

## 📋 Contents

- [Responsibilities](#responsibilities)
- [Directory layout](#directory-layout)
- [Public API](#public-api)
- [`dataFB` contract](#datafb-contract)
- [`_session.py`](#_sessionpy)
- [`_storage.py`](#_storagepy)
- [`_http.py`](#_httppy)
- [`_utils.py`](#_utilspy)
- [`_facebookLogin.py`](#_facebookloginpy)
- [Dependency map](#dependency-map)
- [Development rules](#development-rules)
- [Troubleshooting](#troubleshooting)

---

## 🎯 Responsibilities

`_core` provides shared components for the rest of the library:

- Build a Facebook session from a cookie.
- Normalize HTTP requests through `httpx`.
- Build GraphQL and regular form payloads.
- Parse cookies, `for (;;);` JSON, and HTML tokens.
- Store cookies through a common storage interface.
- Support credential login and two-factor authentication.
- Generate IDs used by Messenger requests.

Modules in `_features` and `_messaging` should reuse these components rather than create separate sessions or transports. Keep TLS verification enabled.

---

## 🏗️ Directory layout

```text
src/fbchat_v2/_core/
├── __init__.py          # Version and module exports
├── _graphql.py          # GraphQL requests and errors for themes and Messenger Notes
├── _http.py             # httpx Client/AsyncClient transport
├── _session.py          # Cookie -> dataFB
├── _storage.py          # SessionStorage implementations
├── _utils.py            # Forms, parsers, cookies, and IDs
├── _facebookLogin.py    # FB4A credential login and 2FA
├── _types.py            # Shared types
├── README.md
└── README_EN.md
```

---

## 🌐 Public API

`src/fbchat_v2/_core/__init__.py` exports:

```python
__all__ = ["_session", "_utils", "_facebookLogin", "__version__"]
```

Storage and low-level HTTP transports are imported directly:

```python
from fbchat_v2._core._http import get_async, post_async
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._core._storage import EnvSessionStorage, FileSessionStorage
```

Most applications need only `dataGetHome`, a storage implementation, and the public features. Use the low-level helpers when writing a module or a custom integration.

---

## 📝 `dataFB` contract

`dataFB` is the shared session dictionary:

```python
{
    "fb_dtsg": "...",
    "fb_dtsg_ag": "...",
    "jazoest": "...",
    "hash": "...",
    "sessionID": "...",
    "FacebookID": "100012345678",
    "clientRevision": "...",
    "cookieFacebook": "c_user=...; xs=...; fr=...; datr=...;",
}
```

Fields required by `_session.REQUIRED_SESSION_FIELDS`:

- `fb_dtsg`
- `jazoest`
- `sessionID`
- `FacebookID`
- `clientRevision`

`cookieFacebook` is added after parsing and is required by most HTTP features and the bridge.

> [!WARNING]
> Treat the whole dictionary as sensitive. The cookie and CSRF values may be enough to perform account actions. Do not log it, send it to analytics, or include it in an exception shown to users.

---

## 💾 `_session.py`

### `dataGetHome`

```python
async def dataGetHome(
    setCookies: str | None = None,
    storage: SessionStorage | None = None,
) -> dict[str, Any] | None: ...
```

Flow:

1. Use `setCookies` when provided.
2. Otherwise call `storage.load()`.
3. Parse the cookie string into an HTTP cookie jar.
4. GET `https://www.facebook.com/` through the async transport.
5. Call `raise_for_status()`.
6. Parse required tokens from HTML.
7. Validate the fields and numeric `FacebookID`.
8. Return `dataFB` or `None`.

```python
import asyncio

from fbchat_v2._core._session import dataGetHome


async def main() -> None:
    data_fb = await dataGetHome("c_user=...; xs=...; fr=...; datr=...;")
    if data_fb is None:
        raise RuntimeError("The Facebook session is invalid.")
    print(data_fb["FacebookID"])


asyncio.run(main())
```

The function returns `None` for an empty cookie, request errors, HTTP status errors, or missing tokens. It does not raise for these ordinary session failures; check the result before continuing.

---

## 📌 `_storage.py`

### `SessionStorage`

```python
class SessionStorage(ABC):
    def load(self) -> str | None: ...
    def save(self, cookies: str) -> None: ...
    def clear(self) -> None: ...
```

### `FileSessionStorage`

```python
storage = FileSessionStorage("src/config.json", key="cookies")
storage.save("c_user=...; xs=...;")
cookie = storage.load()
storage.clear()
```

Behavior:

- Preserves unrelated JSON keys when updating a cookie.
- `load()` returns `None` if it cannot read a cookie, including from a missing or invalid file.
- Reads UTF-8 JSON with or without a BOM. If an existing file is unreadable or does not contain a valid JSON object, `save()` and `clear()` raise `SessionStorageError` and leave the file intact. Write, replace and temporary file cleanup failures also raise `SessionStorageError`.
- Rejects an empty cookie with `ValueError`.
- Writes to a temporary file in the same directory, then atomically replaces the destination.
- Applies mode `0600` to the temporary file on Unix systems.

Atomic writes reduce corruption risk but do not encrypt the cookie. Configure appropriate file permissions or ACLs.

### `EnvSessionStorage`

```python
storage = EnvSessionStorage("FB_COOKIES")
data_fb = await dataGetHome(storage=storage)
```

`save()` changes only the current process environment. It does not persist a system environment variable.

---

## 🌍 `_http.py`

Requests inherit the caller's HTTPX timeouts unless an endpoint sets an
explicit request timeout. An explicit `None` disables that timeout.
Library-owned requests default to 60 seconds per phase.

A read-only thread batch can be replayed once after a token refresh.
If the replacement token is rejected, `session_refreshed` is false and
`retry_after` gives the remaining token refresh cooldown in seconds, up to 30.
The refresh logic never replays writes.

Shared transports:

| Function | Client type | Purpose |
|---|---|---|
| `post_async` | `httpx.AsyncClient` | Non-blocking POST |
| `get_async` | `httpx.AsyncClient` | Non-blocking GET |
| `post_blocking` | `httpx.Client` | Compatibility boundary |
| `get_blocking` | `httpx.Client` | Compatibility boundary |

```python
request = {
    "url": "https://www.facebook.com/api/graphql/",
    "headers": {"Cookie": data_fb["cookieFacebook"]},
    "data": {"fb_dtsg": data_fb["fb_dtsg"]},
    "timeout": 30,
    "verify": True,
}

response = await post_async(request)
response.raise_for_status()
```

The transport:

- Copies kwargs before normalization.
- Extracts `url`, `verify`, and `timeout`.
- Passes `proxy` or the legacy `proxies` mapping to HTTPX when it creates the client.
- Creates and closes a temporary client when none is supplied.
- Never disables TLS implicitly.

If you supply a client, configure TLS when creating it. The request dictionary cannot change that client's TLS settings.

---

## 📌 `_utils.py`

### HTTP and JSON helpers

| Function | Description |
|---|---|
| `mainRequests(url, dataForm, setCookies)` | Build regular POST kwargs |
| `send_request_async(req_kwargs, client=None)` | Send POST and return `httpx.Response` |
| `send_get_request_async(req_kwargs, client=None)` | Send GET and return a response |
| `post_form_json_async(...)` | POST form, validate status, parse JSON |
| `parse_json_response(text, strip_for_loop_prefix=False)` | Parse JSON, optionally stripping its prefix |

```python
from fbchat_v2._core._utils import formAll, post_form_json_async

form = formAll(
    data_fb,
    FBApiReqFriendlyName="ExampleQuery",
    docID="123456789",
)
payload = await post_form_json_async(
    "https://www.facebook.com/api/graphql/",
    form,
    data_fb["cookieFacebook"],
    strip_for_loop_prefix=True,
)
```

### Form builder

`formAll(dataFB, friendlyName, docID, requireGraphql=True)` adds common session tokens and Facebook metadata. Pass `requireGraphql=False` for non-GraphQL form endpoints.

Build a new form dictionary for each request. Do not modify a form shared by concurrent coroutines.

### Cookie, parser, and ID helpers

| Function | Description |
|---|---|
| `parse_cookie_string` | Convert a cookie string to a dictionary |
| `dataSplit` | Parse legacy HTML tokens |
| `clearHTML` | Clean selected HTML markup/entities |
| `formatResults` | Build a simple success/error result |
| `gen_threading_id` | Messenger offline/threading ID |
| `generate_session_id` | Random session ID |
| `generate_client_id` | Client mutation/session ID |
| `str_base` | Convert an integer to another base |

These IDs are protocol values. Do not use them as security tokens or database keys that must be unique.

---

## 🔑 `_facebookLogin.py`

A successful login requires a 2xx response without an API error and valid
session cookies including a numeric `c_user` and nonempty `xs`. The same
checks apply after 2FA. Errors keep numeric codes and local descriptions.
Raw server text and trace IDs are omitted (`fbtrace_id=None`).

The CLI checks the HTTP session and also requires nonempty `datr` and `fr`
before saving a session for the starter bot. `fbchat doctor` reports the
HTTP check and the bot's cookie requirements separately.

### API

```python
login = loginFacebook(
    username,
    password,
    AuthenticationGoogleCode=None,
    proxies=None,
)
result = await login.main()
```

`main()` submits the FB4A form through async HTTPX. Sync callers can use `main_blocking()`.

### Two-factor authentication

`AuthenticationGoogleCode` accepts:

- A current 6 to 8 digit OTP.
- A TOTP shared secret processed locally with `pyotp`.

The module does not send the shared secret to an external OTP service. It removes spaces when normalizing input; an invalid base32 secret returns an error without logging the secret.

### Configuration

Legacy FB4A API key and app access token defaults are built into the module. Optional overrides:

```powershell
$env:FBCHAT_API_KEY = "<override>"
$env:FBCHAT_APP_ACCESS_TOKEN = "<override>"
```

Keep override values in the runtime environment. `loginFacebook(proxies=...)`
accepts a fixed proxy or a mapping by scheme. For APIs that use a cookie session,
set the proxy on [`AccountTransport`](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md#chạy-bot-dài-hạn)
or your own HTTP client.

### Checkpoint failures

Login with a username and password may require 2FA or a device checkpoint. It can also return an unfamiliar error subcode or a malformed response such as code `-1`. Read the sanitized description and use a cookie session if the private login endpoint is unstable. Passing mock tests does not prove that login works with a real account.

---

## 🔗 Dependency map

```mermaid
flowchart TD
    A[Application] --> B[_session.dataGetHome]
    B --> C[_storage.SessionStorage]
    B --> D[_utils.send_get_request_async]
    D --> E[_http.get_async]
    E --> F[httpx.AsyncClient]

    G[_features] --> H[_utils.formAll]
    G --> I[_utils.post_form_json_async]
    I --> J[_http.post_async]

    K[_messaging] --> H
    K --> D
```

`_core` does not import `_features` or `_messaging`. Keep dependencies one-directional to avoid circular imports.

---

## 📏 Development rules

- New public I/O APIs are async-first.
- Use `httpx.AsyncClient` for async network I/O.
- Accept `client=` when callers can benefit from connection-pool reuse.
- Use finite timeouts and call `raise_for_status()`.
- Separate request building, transport, and parsing for unit tests.
- Do not mutate caller dictionaries or global per-request state.
- Keep TLS verification enabled.
- Never log cookies, passwords, OTP values, access tokens, or full `dataFB` objects.
- Blocking helpers use `_blocking`; do not add redundant `_sync` or `_async` aliases.

---

## 🩺 Troubleshooting

| Symptom | Common cause | Check |
|---|---|---|
| `dataGetHome()` returns `None` | Expired cookie or changed HTML tokens | Inspect missing field names, never values |
| HTTP 401/403 | Invalid session or CSRF token | Refresh cookie and inspect account checkpoint |
| HTTP timeout | Network, proxy, or slow endpoint | Apply explicit timeouts and bounded application retries |
| JSON parse error | Prefix or response schema changed | Inspect a sanitized excerpt and prefix handling |
| Coroutine warning | Async API called like sync code | Add `await` or `create_task` |
| Login code `-1` | Malformed response or transport error | Read description, check overrides, prefer cookie login |
| File storage returns `None` | Invalid JSON or wrong key | Validate UTF-8 JSON and the `cookies` key |

Limit session diagnostics to non-sensitive metadata, such as missing field names. Do not print cookie values to the terminal or logs.
