# `_features._facebook` — Facebook Personal Account Features

> Work with posts, profiles, friends, and Marketplace using `dataFB` and async `httpx` transport.

[![Tiếng Việt](https://img.shields.io/badge/Ti%E1%BA%BFng%20Vi%E1%BB%87t-0b8ecf?style=flat-square)](README.md)
[![DOCS](https://img.shields.io/badge/DOCS-2563eb?style=flat-square)](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md)

---

## 📋 Feature Modules Overview

| Module | Function | GraphQL Mutation / Endpoint |
|---|---|---|
| `_reactionPost.py` | Add or remove a reaction on a Facebook post | `CometUFIFeedbackReactMutation` |
| `_createPost.py` | Request a public timeline post | `ComposerStoryCreateMutation` |
| `_archivePost.py` | Archive a personal timeline post | `useCometArchivePostMutation` |
| `_deletePost.py` | Delete a post (move to trash) | `useCometTrashPostMutation` |
| `_changeBio.py` | Update profile bio | `ProfileCometSetBioMutation` |
| `_get_user_info.py` | Get detailed user profile information | Profile Comet query |
| `_unFriend.py` | Unfriend a user by Facebook ID | `FriendingCometUnfriendMutation` |
| `_blocking.py` | Block or unblock a user | `ProfileCometActionBlockUserMutation` / `BlockingSettingsBlockMutation` |
| `_search.py` | Search Facebook users | Comet Search query |
| `_notification.py` | Read notification feed | Comet Notifications query |
| `_marketplace.py` | Create & read Marketplace listings | Comet Marketplace mutations |
| `_professional.py` | Enable / disable Professional Mode | `ProfileCometProfessionalModeMutation` |
| `_registerOnProfile.py`| Register an Additional Profile | Comet Additional Profile mutation |

---

## 🌟 Spotlight: `_reactionPost.py` (Post Reactions)

Use [`_reactionPost.py`](_reactionPost.py) to add or remove reactions on Facebook posts.

### 1. Function Syntax

```python
from fbchat_v2._features._facebook import _reactionPost

result = await _reactionPost.func(
    dataFB,
    postID="123456789012345",
    typeReactions="LOVE",
    client=client,
)
```

### 2. Supported Reactions

Reaction names are case-insensitive:

| Reaction | Input Value | Supported Aliases |
|---|---|---|
| 👍 Like | `"LIKE"` | `"like"`, `"Like"` |
| ❤️ Love | `"LOVE"` | `"love"`, `"Love"` |
| 🥰 Care | `"CARE"` | `"SUPPORT"`, `"care"`, `"support"` |
| 😆 Haha | `"HAHA"` | `"haha"`, `"Haha"` |
| 😮 Wow | `"WOW"` | `"wow"`, `"Wow"` |
| 😢 Sad | `"SAD"` | `"SORRY"`, `"sad"`, `"sorry"` |
| 😡 Angry | `"ANGRY"` | `"ANGER"`, `"angry"`, `"anger"` |
| 🔄 **Unreact** | `"UNDO"` | `"UNREACT"`, `"NONE"` |

### 3. Architecture & Key Advantages

- Post IDs are Base64-encoded as `feedback:<postID>`. An existing valid Base64 feedback token is kept unchanged to avoid encoding it twice.
- Attribution uses the current timestamp in milliseconds, the account's actor ID, and the referrer `/{actor_id}`. The request also includes a generated session ID and client mutation ID. None of these values guarantees protection from bot detection or account checkpoints.
- HTTP failures, invalid data, and GraphQL errors are returned as `{"error": 1, "messages": ...}` dictionaries. Callers still need to check the result before continuing.

### 4. Practical Code Example

```python
import asyncio
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._features._facebook import _reactionPost


async def main():
    cookies = "PASTE_YOUR_FACEBOOK_COOKIE_HERE"
    dataFB = await dataGetHome(cookies)

    post_id = "1000123456789_9876543210"

    # React with Love
    res_love = await _reactionPost.func(dataFB, postID=post_id, typeReactions="LOVE")
    print(res_love)
    # {'success': 1, 'messages': 'Thả reaction thành công!'}

    # React with Haha
    res_haha = await _reactionPost.func(dataFB, postID=post_id, typeReactions="haha")
    print(res_haha)

    # Unreact (remove previous reaction)
    res_undo = await _reactionPost.func(dataFB, postID=post_id, typeReactions="UNREACT")
    print(res_undo)
    # {'success': 1, 'messages': 'Gỡ reaction thành công!'}


if __name__ == "__main__":
    asyncio.run(main())
```

---

## 📖 Quick Start for Other Modules

### Create, Archive & Delete Posts

> **Only use `_createPost.func` for content you can share publicly.** The function
> offers no other audience setting. Check who can see the post on Facebook.

```python
from fbchat_v2._features._facebook import _createPost, _archivePost, _deletePost

# Requests a public audience (base_state=EVERYONE).
post = await _createPost.func(dataFB, "Hello from fbchat-v2!")

# Archive a post
archived = await _archivePost.func(dataFB, postID="123456789", typePost="my_post")

# Delete a post (move to trash)
deleted = await _deletePost.func(dataFB, postID="123456789", typePost="my_post")
```

### Friend Management & Interactivity

```python
from fbchat_v2._features._facebook import _unFriend, _blocking, _get_user_info, _search

# Unfriend
unfriended = await _unFriend.func(dataFB, friendID="100012345678")

# Block / unblock
blocked = await _blocking.func(dataFB, idUser="100012345678", choiceInteract="block")
unblocked = await _blocking.func(
    dataFB, idUser="100012345678", choiceInteract="unblock"
)

# Fetch profile info
user_info = await _get_user_info.func(dataFB, userID="100012345678")

# Search users
search_res = await _search.func(dataFB, keywordSearch="John Doe")
```
