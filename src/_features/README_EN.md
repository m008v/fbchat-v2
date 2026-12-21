# `_features` - Async Facebook feature layer

> Facebook account actions and thread administration using `dataFB` and the `httpx` transport from `_core`.

[![Tiếng Việt](https://img.shields.io/badge/Ti%E1%BA%BFng%20Vi%E1%BB%87t-0b8ecf?style=flat-square)](README.md)
[![DOCS](https://img.shields.io/badge/DOCS-2563eb?style=flat-square)](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md)

## 📋 Contents

- [Responsibilities](#responsibilities)
- [Directory layout](#directory-layout)
- [Public API](#public-api)
- [Async call contract](#async-call-contract)
- [Facebook features](#facebook-features)
- [Thread features](#thread-features)
- [Reusing an HTTP client](#reusing-an-http-client)
- [Results and errors](#results-and-errors)
- [Dependency map](#dependency-map)
- [Adding a feature](#adding-a-feature)
- [Troubleshooting](#troubleshooting)

---

## 🎯 Responsibilities

`_features` handles actions other than sending and receiving messages:

- Update profiles and bios.
- Create timeline posts.
- Search users and fetch profile information.
- Block or unblock users and read notifications.
- Manage Professional mode, additional profiles, and Marketplace items.
- Fetch inbox and thread metadata.
- Change group names, emojis, nicknames, and administrators.

It receives `dataFB` from `fbchat_v2._core._session.dataGetHome()`. It does not read cookies from application configuration or manage the bot lifecycle.

---

## 🏗️ Directory layout

```text
src/fbchat_v2/_features/
├── _facebook/
│   ├── README.md                # Dedicated Facebook features documentation
│   ├── _archivePost.py          # Archive a timeline post
│   ├── _blocking.py             # Block/unblock a user
│   ├── _changeBio.py            # Update bio
│   ├── _createPost.py           # Create a timeline post
│   ├── _deletePost.py           # Delete a timeline post
│   ├── _get_user_info.py        # Profile information
│   ├── _marketplace.py          # Marketplace create/read
│   ├── _notification.py         # Notifications
│   ├── _professional.py         # Professional mode
│   ├── _reactionPost.py         # React to or unreact a post
│   ├── _registerOnProfile.py    # Additional profile
│   ├── _search.py               # User search
│   └── _unFriend.py             # Unfriend a user
├── _thread/
│   ├── _addAdmin.py
│   ├── _all_thread_data.py
│   ├── _changeEmoji.py
│   ├── _changeNameThread.py
│   └── _changeNickname.py
├── README.md
└── README_EN.md
```

---

## 🌐 Public API

`_features._facebook.__all__`:

```python
[
    "_blocking",
    "_changeBio",
    "_createPost",
    "_get_user_info",
    "_marketplace",
    "_notification",
    "_professional",
    "_registerOnProfile",
    "_search",
    "_unFriend",
    "_archivePost",
    "_deletePost",
    "_reactionPost",
]
```

`_features._thread.__all__`:

```python
[
    "_changeNickname",
    "_addAdmin",
    "_changeEmoji",
    "_changeNameThread",
    "_all_thread_data",
]
```

Import modules so that calls to the shared name `func` remain clear:

```python
from fbchat_v2._features._facebook import _search
from fbchat_v2._features._thread import _changeEmoji

users = await _search.func(data_fb, "Minh")
changed = await _changeEmoji.func(data_fb, "thread-id", "🔥")
```

---

## 📝 Async call contract

Every network feature in this directory is a coroutine. Signatures generally follow:

```python
async def func(
    dataFB: dict[str, Any],
    feature_value: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    ...
```

Rules:

- Always use `await`.
- Pass `client=` by keyword.
- Close the client yourself if you created it.
- Invalid input may raise `ValueError` or `NotImplementedError` before I/O.
- Feature functions normally return `{"error": 1, ...}` for HTTP and parser failures.

---

## ✨ Facebook features

See [`src/fbchat_v2/_features/_facebook/README.md`](_facebook/README.md) for descriptions and examples of the 13 modules.

### `_reactionPost.py`

```python
result = await _reactionPost.func(
    data_fb,
    postID="123456789012345",
    typeReactions="LOVE",
    client=client,
)
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `dataFB` | `dict` | *Required* | Session state from `dataGetHome()` |
| `postID` | `str` | *Required* | Facebook post ID (numeric string or Base64 `feedback:...`) |
| `typeReactions` | `str` | *Required* | Reaction type: `LIKE`, `LOVE`, `CARE`, `HAHA`, `WOW`, `SAD`, `ANGRY`, or `UNDO`/`UNREACT` |
| `client` | `httpx.AsyncClient` | `None` | Shared HTTP client (optional) |

- Uses `CometUFIFeedbackReactMutation` (doc_id `27646120298312844`).
- Encodes numeric post IDs as Base64 `feedback:<postID>`.
- Reaction names are case-insensitive and accept aliases (`love`, `CARE`, `support`, `sorry`, `undo`...).
- Pass `typeReactions="UNDO"` or `"UNREACT"` to remove a reaction.
- On success:
  ```python
  {"success": 1, "messages": "Thả reaction thành công!"}
  # or when unreacting:
  {"success": 1, "messages": "Gỡ reaction thành công!"}
  ```

### `_changeBio.py`

```python
result = await _changeBio.func(
    data_fb,
    "Building an async bot",
    uploadPost=False,
    client=client,
)
```

| Parameter | Meaning |
|---|---|
| `newContents` | New bio text |
| `uploadPost` | Whether to request sharing the update |

Success returns `{"success": 1, "messages": "..."}`. GraphQL or transport failures return an error dictionary.

### `_createPost.py`

> **Only use this for content you can share publicly.** The function always
> requests a public audience and offers no other audience setting. A successful
> response does not confirm who can see the post. Check the audience on Facebook.

```python
# Requests a public audience (base_state=EVERYONE).
result = await _createPost.func(
    data_fb,
    "A post from fbchat-v2",
    client=client,
)
```

Empty text is rejected. The signature includes `attachmentID`, but it is not supported because the Composer attachment schema is not stable. Passing a value raises `NotImplementedError`; it does not fall back to a text-only post.

```python
{
    "success": 1,
    "messages": "Tạo bài viết thành công!",
    "urlPost": "https://www.facebook.com/...",
}
```

### `_archivePost.py`

```python
result = await _archivePost.func(
    data_fb,
    "1234567890",
    typePost="my_post",
    client=client,
)
```

Archives a post with `useCometArchivePostMutation`. The call is similar to `_deletePost`.

### `_deletePost.py`

```python
result = await _deletePost.func(
    data_fb,
    "1234567890",
    typePost="my_post",
    client=client,
)
```

Moves a post to the trash with `useCometTrashPostMutation`.

- `postID`: The ID of the post.
- `typePost`: The type of the post (`"my_post"` for your own posts, `"others"` for shared posts or others' posts). Returns `success` if successful.

### `_professional.py`

```python
enabled = await _professional.func(data_fb, True, client=client)
disabled = await _professional.func(data_fb, "off", client=client)
```

`statusBusiness` accepts booleans and normalized strings such as `on`, `off`, `bật`, and `tắt`. Other values raise `ValueError`.

### `_search.py`

```python
result = await _search.func(data_fb, "m008v", client=client)
```

```python
{
    "success": 1,
    "searchResults": "Tìm kiếm Facebook: ...",
    "searchResultsDict": [
        {"name": "...", "id": "...", "url": "..."},
    ],
}
```

The parser deduplicates by ID and returns at most five users. An empty keyword raises `ValueError`.

### `_unFriend.py`

```python
result = await _unFriend.func(
    data_fb,
    friendID="100012345678",
    client=client,
)
```

| Parameter | Type | Description |
|---|---|---|
| `friendID` | `str` | Facebook user ID (UID) of the friend to remove |

Uses the `FriendingCometUnfriendMutation` GraphQL mutation (doc_id `8752443744796374`). The friend ID is automatically base64-encoded as `restrictedUserNode{friendID}`. Returns `{"success": 1, "messages": "Xóa bạn bè thành công!"}` on success.

### `_blocking.py`

```python
blocked = await _blocking.func(
    data_fb,
    "100012345678",
    "block",
    client=client,
)
unblocked = await _blocking.func(
    data_fb,
    "100012345678",
    "unblock",
    client=client,
)
```

`choiceInteract` accepts only `block` or `unblock`; it does not rely on ambiguous truthy values.

### `_registerOnProfile.py`

```python
result = await _registerOnProfile.func(
    data_fb,
    newName="Additional profile",
    newUsername="new-username",
    client=client,
)
```

Availability depends on account eligibility and Facebook rollouts. Always inspect `result.get("error")` even when the HTTP status is 200.

### `_notification.py`

```python
result = await _notification.func(data_fb, client=client)
items = result.get("NotificationResults", [])
for item in items[:5]:
    print(item)
```

The result is a dictionary, not a list. Read `NotificationResults` before slicing; `result[:2]` raises an error involving `slice(None, 2, None)`.

### `_get_user_info.py`

```python
profile = await _get_user_info.func(
    data_fb,
    "100012345678",
    client=client,
)
```

Possible result fields:

```python
{
    "idUser": "...",
    "nameUser": "...",
    "firstName": "...",
    "Username": "...",
    "thumbSrc": "...",
    "urlProfile": "...",
    "genderUser": "Male (Nam)",
    "alternateName": None,
    "chatWithUSerIsNonFriend": False,
}
```

If the profile is missing from the payload, the module returns an error dictionary instead of trying to read `profiles[userID]`.

### `_marketplace.py`

Create an item:

```python
result = await _marketplace.createItem(
    data_fb,
    nameItem="Mechanical keyboard",
    brandItem="Custom",
    priceItem=1200000,
    currencyItem="VND",
    decriptionItem="Good condition",
    hashtagList=["keyboard", "mechanical"],
    typeItem="Electronics & computers",
    photoIDList=["photo-id"],
    locationSeller={"latitude": 10.776, "longitude": 106.700},
    client=client,
)
```

Read an item:

```python
details = await _marketplace.getInformationProductItemMarketPlace(
    data_fb,
    "product-id",
    client=client,
)
```

Pre-request validation includes a non-empty name, at least one photo, numeric non-negative price, valid coordinates, and a supported item category.

---

## ✨ Thread features

### `_all_thread_data.py`

```python
threads = await _all_thread_data.func(data_fb, client=client)
```

```python
{
    "dataGet": "{...}",
    "ProcessingTime": 0.42,
    "last_seq_id": "...",
    "dataAllThread": {
        "threadIDList": ["..."],
        "threadNameList": ["..."],
        "countThread": 1,
    },
}
```

`dataGet` is a JSON string containing the parsed GraphQL batch. The result is a dictionary with named fields, so do not read it with `result[0]`.

Parse a loaded thread:

```python
info = await _all_thread_data.features(
    threads["dataGet"],
    "thread-id",
    "threadInfomation",
)
```

Supported `commandUse` values:

| Command | Result |
|---|---|
| `getAdmin` | `adminThreadList` |
| `threadInfomation` | Name, emoji, counts, approval, and join link |
| `exportMemberListToJson` | JSON-formatted member records |

The legacy spelling `threadInfomation` is preserved for compatibility. Unsupported commands return an error dictionary.

If Facebook omits an admin or participant list or returns `null`, `features()`
uses an empty list and a count of `0` for that list only. Counts reflect loaded
entries. `getAdmin` and `exportMemberListToJson` skip entries without a valid ID,
so they may return fewer records.

Thread and member names are preserved as received when they are strings.
Other values become `None` in Python or `null` in exported JSON.

`avatarUrl` accepts absolute HTTP or HTTPS URLs with a host and no credentials.
Valid URLs retain their original signature and query parameter order. The parser
checks syntax only. It does not fetch images or verify hosts. Invalid URLs become
`null` in the export. Members with valid IDs are still included and the original
`dataGet` stays unchanged.

### Thread mutations

```python
renamed = await _changeNameThread.func(
    data_fb,
    "thread-id",
    "New group name",
    client=client,
)

emoji = await _changeEmoji.func(
    data_fb,
    "thread-id",
    "🔥",
    client=client,
)

nickname = await _changeNickname.func(
    data_fb,
    "thread-id",
    "user-id",
    "Nickname",
    client=client,
)

added = await _addAdmin.func(
    data_fb,
    "thread-id",
    "user-id",
    statusChoice=True,
    client=client,
)
removed = await _addAdmin.func(
    data_fb,
    "thread-id",
    "user-id",
    statusChoice=False,
    client=client,
)
```

Empty names and emojis are rejected before I/O. Use `statusChoice=False` to remove administrator privileges. The current account must have permission, and the target must be a member of a valid group.

---

## 🌍 Reusing an HTTP client

The caller's client supplies the phase timeouts unless an endpoint sets
its own request timeout. In this example each connection attempt has a
10-second limit. Reads, writes and pool waits each have a 30-second limit.
The read-only thread batch makes up to three attempts on network errors
or timeouts. Each attempt has its own limits.

Use one client for a multi-request workflow:

```python
import asyncio
import httpx

from fbchat_v2._features._facebook import _notification, _search
from fbchat_v2._features._thread import _all_thread_data

async with httpx.AsyncClient(
    timeout=httpx.Timeout(30, connect=10),
) as client:
    notifications, users, threads = await asyncio.gather(
        _notification.func(data_fb, client=client),
        _search.func(data_fb, "Minh", client=client),
        _all_thread_data.func(data_fb, client=client),
    )
```

Run only independent actions concurrently. Do not gather mutations whose order matters.

---

## 🩺 Results and errors

Legacy modules do not yet use a single result format. Two common forms are:

```python
{"success": 1, "messages": "..."}
{"error": 1, "messages": "..."}
```

Read functions use keys specific to each feature. Check the result type and error field before reading data:

```python
result = await _search.func(data_fb, query)
if not isinstance(result, dict):
    raise TypeError("The feature did not return a dictionary.")
if result.get("error"):
    logger.warning("Search failed: %s", result.get("messages"))
else:
    users = result.get("searchResultsDict", [])
```

HTTP 200 alone does not confirm success. Facebook can return errors in GraphQL `errors`, nested payloads, or null fields.

For `my_post`, archive and delete encode the current account as the story
owner. Mutations require confirmation from the requested operation. For
example, a reaction needs `feedback_react.success=true`. A response with
GraphQL errors cannot confirm a partial result. Thread administration also
checks for explicit failure in the outer response and its `payload`.

---

## 🔗 Dependency map

```mermaid
flowchart LR
    A[dataFB] --> B[_features._facebook]
    A --> C[_features._thread]
    B --> D[formAll]
    C --> D
    D --> E[post_form_json_async]
    E --> F[httpx.AsyncClient]
    F --> G[Facebook private endpoints]
```

`_features` depends on `_core`; imports must not go in the opposite direction.

---

## 📌 Adding a feature

1. Validate input before I/O.
2. Separate `_build_request`, transport, and `_parse_response`.
3. Expose an async-first function using the module naming convention.
4. Accept keyword-only `client: httpx.AsyncClient | None = None`.
5. Reuse `_core` helpers instead of creating another transport.
6. Use finite timeouts and TLS verification.
7. Do not report success when `data` is missing or `errors` exists.
8. Do not silently ignore unsupported arguments.
9. Test empty input, missing fields, GraphQL errors, and success.
10. Update the Vietnamese and English READMEs and the relevant page in `docs/`.

---

## 🩺 Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `slice(None, 2, None)` in notifications | A dictionary was sliced like a list | Read `NotificationResults` first |
| `All Thread Data: 0` | A response dictionary was indexed numerically | Use `dataAllThread` or `dataGet` |
| Missing GraphQL batch object `o0` | Schema changed or the batch returned an error | Inspect a sanitized error payload |
| Empty search result | No match or rendering strategy changed | Check `error`, not just list length |
| Post attachment failure | Composer attachment schema is unsupported | Omit `attachmentID` or implement and test the schema |
| Professional mode `ValueError` | Invalid state | Pass bool, `on/off`, or `bật/tắt` |
| Slow repeated HTTP calls | Every call creates a temporary client | Inject one reusable `httpx.AsyncClient` |
| HTTP 200 but action failed | Error is embedded in JSON | Validate `error`, `errors`, and required fields |

Do not hide parser failures behind `except Exception: return {}`. Return enough sanitized context for callers to identify where the request failed.
