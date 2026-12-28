# Conversations and group management

Use `threadID` to select a conversation and `idUser` to select a member. Modules in `fbchat_v2._features._thread` act on behalf of the [signed-in account](#session).

## Find a group in the inbox {#threads-inbox}

`await _all_thread_data.func(data_fb)` requests up to 50 conversations from the first page of `INBOX`. The ID list includes only entries with a valid `thread_fbid`. If a group is missing, check its ID against a recent [message event](#mqtt).

```python
from fbchat_v2._features._thread import _all_thread_data


async def inbox_groups(data_fb):
    batch = await _all_thread_data.func(data_fb)
    groups = batch["dataAllThread"]
    return list(zip(groups["threadIDList"], groups["threadNameList"]))
```

Each pair contains a string ID and a name that may be `None`. `countThread` counts the entries in `dataAllThread`. Both `last_seq_id` and `dataGet` are top-level fields of `batch`. Keep `dataGet` out of logs because this JSON string contains data from multiple conversations.

## Read members and admins {#threads-members}

Call `await _all_thread_data.features(batch["dataGet"], thread_id, command)` repeatedly to inspect the same group without fetching the inbox again. Commands are case sensitive. Use the exact spelling `threadInfomation` in this release.

| `command` | Result when the group is present |
| --- | --- |
| `threadInfomation` | A dict with `nameThread`, `memberCount`, `adminThreadCount`, `messageCount` and group join settings. |
| `getAdmin` | A dict with a list of string IDs in `adminThreadList`. |
| `exportMemberListToJson` | A list of JSON strings. Each string holds one object keyed by member ID. |

If the group is missing or the data is invalid, `features` can return a string. An unknown command can return a dict with an `error` key. Check the result shape before iterating.

```python
import json
from fbchat_v2._features._thread import _all_thread_data


async def member_names(data_fb, thread_id):
    batch = await _all_thread_data.func(data_fb)
    rows = await _all_thread_data.features(
        batch["dataGet"], thread_id, "exportMemberListToJson"
    )
    if not isinstance(rows, list):
        raise LookupError("Could not read group members")
    return {
        member_id: member.get("nameFB")
        for row in rows
        for member_id, member in json.loads(row).items()
    }
```

## Change names, nicknames and emoji {#threads-customize}

Each operation returns a dict with `status` and `message`. Report success only when `status == "success"`. For bot commands, check the target group and the sender’s permissions before calling the function.

| Call | What changes |
| --- | --- |
| `await _changeNameThread.func(data_fb, thread_id, name)` | The name of the group. |
| `await _changeEmoji.func(data_fb, thread_id, emoji)` | The default emoji for the conversation. |
| `await _changeNickname.func(data_fb, thread_id, user_id, nickname)` | One member’s nickname in this group. |

```python
from fbchat_v2._features._thread import _changeNickname


async def rename_member(data_fb, thread_id, user_id, nickname):
    if not nickname.strip():
        raise ValueError("A nickname is required")
    result = await _changeNickname.func(
        data_fb, thread_id, user_id, nickname.strip()
    )
    if result.get("status") != "success":
        raise RuntimeError("Nickname change rejected")
    return result["message"]
```

## Grant and revoke admin access {#threads-admin}

> [!WARNING]
> `await _addAdmin.func(data_fb, thread_id, user_id, statusChoice=True)` grants admin access by default. Pass the boolean `False` to revoke access. The string `"false"` is truthy in Python and will request a grant.

Authorizing a user to run a bot command does not give the bot account admin privileges on Messenger. Confirm both IDs before changing roles, check `status`, then fetch fresh data to verify `getAdmin`. The [group manager example](#examples-group) shows how to restrict commands by group and sender.
