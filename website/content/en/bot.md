# Building a bot with MessengerBot

`MessengerBot` runs one account and receives events through the Go bridge. `BotRouter` selects handlers for each event. `BotContext` gives each handler the event, command arguments and methods for replying. To try a single `/ping` command, start with the [CLI bot](#first-bot).

## Add a command and restrict its senders {#bot-commands}

[Install the bridge](#e2ee-setup) and [sign in](#session) first. Set `FB_CHAT_JID` to the JID of your E2EE test chat and `FB_ADMIN_ID` to the ID of the person sending commands from a second account. This example opens the session store the same way as the [framework example]({{source}}/examples/05_framework_bot.py).

```python
import asyncio
import os

from fbchat_v2 import BotContext, BotRouter, MessengerBot
from fbchat_v2._core._session_config import open_session_storage

admin_id = os.environ["FB_ADMIN_ID"].strip()
chat = os.environ["FB_CHAT_JID"].strip()
if not admin_id or not chat:
    raise ValueError("Set FB_ADMIN_ID and FB_CHAT_JID")

bot = MessengerBot("support", storage=open_session_storage())
commands = BotRouter()


@commands.command(
    "ping",
    aliases=("p",),
    allowed_senders={admin_id},
    e2ee_only=True,
    when=lambda event: event.target == chat,
)
async def ping(ctx: BotContext) -> None:
    result = await ctx.reply("pong")
    if result.get("deliveryStatus") == "unknown":
        print("Check delivery before retrying")


bot.include_router(commands)
asyncio.run(bot.run())
```

Send `/p` in the selected chat. The authorized account should receive `pong`. For `/P one  two`, `ctx.command` is `"p"`, `ctx.args` is `("one", "two")` and `ctx.raw_args` preserves both spaces between the words. To use `!ping`, set `prefix="!"` on the decorator.

- `allowed_senders` checks `event.sender_id`. `None` allows all senders and an empty set disables the command. Drop empty strings when parsing IDs from configuration.
- `when` is a synchronous predicate. Check `event.target` here to restrict the chat. Regular messages use an `int` thread ID and E2EE messages use a `str` JID.
- Choose either `e2ee_only` or `regular_only`, or leave both off to accept messages from both channels.

## Understand routing order and middleware {#bot-routing}

`@bot.on_message` receives a `BotMessage` containing text. The bot awaits each callback in turn before dispatching the event to the router. If both paths reply to `/ping`, the sender may get two responses. The [webhook](#webhooks) also registers through `on_message`, so control what it forwards separately.

The router checks its own routes in registration order before visiting child routers. Commands default to `stop_on_match=True`. Once a command matches, the router skips later routes even if middleware blocks the command. Other event decorators allow further matches by default. To handle only the remaining text, place a general text handler in a child router after the command router. Messages from unauthorized senders can also reach this fallback, so check permissions on every sensitive route.

Insert this block before `asyncio.run`. Middleware runs for each matching route. Call `await call_next()` once to continue or `return` to stop. `ctx.state` is local to that invocation of the route.

```python
@bot.use
async def check_target(ctx: BotContext, call_next) -> None:
    if ctx.event.target != chat:
        return
    ctx.state["is_admin"] = ctx.event.sender_id == admin_id
    await call_next()


@bot.on_error
async def report(ctx: BotContext, error: BaseException) -> None:
    print(ctx.event.kind, type(error).__name__)
```

A child router inherits middleware and can define its own `@commands.on_error`. Errors in `when` occur before middleware runs, so the error handler must work with an empty `ctx.state`. Keep message bodies and session data out of logs.

## Handle messages, attachments and interactions {#bot-events}

| Decorator | What to check |
| --- | --- |
| `@bot.on_text(pattern=r"^hello\b")` | The regex searches `event.text`. Anchor it with `^` to match only the start. |
| `@bot.on_attachment(attachment_type="image")` | Any item in `event.attachments` can be the matching image. |
| `@bot.on_reaction()` | Use `event.emoji` and `event.is_unreaction` to distinguish adding a reaction from removing one. |
| `@bot.on_edit()` and `@bot.on_unsend()` | Match `event.message_id`. Check `event.target` before posting to the chat. |
| `@bot.on_typing()` | `event.is_typing` indicates whether someone started or stopped typing. |

`await ctx.reply(text)` quotes the current message, `await ctx.send_text(text)` posts a new one and `await ctx.react("👍")` requires a message ID. In an image handler, select the file with `image = next(a for a in ctx.event.attachments if a.type == "image")` and download it with `await ctx.download_attachment(image)`. See [bridge actions](#bridge-actions) for more options.

## Track delivery, read and played receipts {#bot-receipts}

One E2EE event can acknowledge several messages. Each matching handler runs once for the batch. Register one function for all three event kinds before starting the bot.

```python
@bot.on_event("delivery_receipt")
@bot.on_read_receipt()
@bot.on_event("played_receipt")
async def receipt(ctx: BotContext) -> None:
    event = ctx.event
    if event.e2ee:
        print(event.receipt_type, len(event.message_ids))
    else:
        print("Read through", event.watermark_ts)
```

`message_id` holds the first ID in the batch. The parser scans the first 256 input items and keeps up to 64 distinct valid IDs in arrival order. Regular chat `read_receipt` events use a millisecond `watermark_ts` and an empty `message_ids` tuple. By default the bot filters out its own events, including `sender`, `read-self` and `played-self` receipts. Guard against reply loops if you set `include_self_events=True`.

## Pick the right sample to customize {#bot-source}

| Starting point | Where to configure it |
| --- | --- |
| [`fbchat init`](#first-bot) | The starter replies to `/ping` only in the E2EE chat selected by `FB_CHAT_JID`. |
| [`examples/05_framework_bot.py`]({{source}}/examples/05_framework_bot.py) | Use decorators and `include_router` to add groups of commands or middleware. |
| [`src/main.py`]({{source}}/src/main.py) | The source checkout bot has its own `_handlers` table for `/help`, `/ping`, `/id`, `/echo`, `/search` and `/unsend`. |

For `src/main.py`, copy `src/config.example.json` to `src/config.json` if needed, choose a `prefix`, replace the sample IDs in `admins` and keep `log_message_content` and `debug_errors` set to `false`. An empty admin list disables `/unsend`. This command can recall only the last E2EE message ID the bot saved for that chat. The script reads `FB_COOKIES` or `FB_SESSION_KEY` to open a session. If you specify `FB_SESSION_FILE`, supply its matching key too.
