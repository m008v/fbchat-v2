# Five runnable example bots

Pick a bot for the workflow you want to test. Examples 01 and 02 use MQTT, 03 handles E2EE, 04 forwards messages to a webhook and 05 combines commands with middleware. Run one example at a time to keep bots from replying to each other.

## Get the v{{version}} source files {#examples-setup}

The scripts live in the repository’s `examples/` directory. Activate a [Python virtual environment](#install), check out the tagged source and install the matching package from PyPI. Run the remaining commands from the root of that checkout.

```bash
git clone --depth 1 --branch v{{version}} {{repo}}.git
cd fbchat-v2
python -m pip install "fbchat-v2=={{version}}"
```

| Example | Session source | Prerequisites |
| --- | --- | --- |
| [01](#examples-echo), [02](#examples-group) | `FB_COOKIES` environment variable | A numeric test group ID in `FB_THREAD_ID`. |
| [03](#examples-e2ee) | `FB_COOKIES` | The [Go bridge](#e2ee-setup) and `FB_CHAT_JID`. |
| [04](#examples-webhook), [05](#examples-framework) | Encrypted [CLI](#cli) session | The Go bridge and the extras listed for each script below. |

> [!WARNING]
> Use a test account in conversations where participants have agreed to the test. Examples 04 and 05 do not filter by `FB_THREAD_ID`. Example 04 can forward text from other conversations. Supply [cookies and keys](#security) through the runtime environment and keep them out of scripts and shell history.

## 01. Echo text in one group {#examples-echo}

Set `FB_COOKIES` and `FB_THREAD_ID`, then run [01_echo_bot.py]({{source}}/examples/01_echo_bot.py).

```bash
python examples/01_echo_bot.py
```

From another account, send a short message in the selected group. Check that the bot receives it over [MQTT](#mqtt) and echoes it back verbatim. The [shared filter]({{source}}/examples/_common.py) skips the bot’s own messages, missing message or sender IDs, blank text and messages longer than 2,000 characters.

## 02. Manage a group and run a poll {#examples-group}

Keep the settings from example 01 and set `FB_ADMIN_ID` to the numeric ID of a separate account that will issue admin commands. Run [02_group_manager.py]({{source}}/examples/02_group_manager.py).

```bash
python examples/02_group_manager.py
```

1. From the configured admin account, send `/members An` to find up to 20 members by name. To [change a nickname](#threads-customize) with the member’s consent, use `/nick ID An` with their actual ID.
2. Send `/poll ☕ | Espresso | Latte`. A question accepts two to six distinct choices.
3. Have a member send `1` and then `2` to change their vote. Check that `/results` counts only their latest choice. The admin ends the poll with `/close`.

The bot keeps one poll in memory for up to 1,000 voters. Restarting the process clears the results.

## 03. Reply in an E2EE chat {#examples-e2ee}

Set `FB_COOKIES` and copy the exact `data.chatJid` from an [E2EE event](#e2ee-listener) into `FB_CHAT_JID`. Do not guess the JID by appending a suffix to the group ID. Install the matching bridge if needed and run [03_e2ee_bot.py]({{source}}/examples/03_e2ee_bot.py).

```bash
fbchat bridge install
python examples/03_e2ee_bot.py
```

Wait for `E2EE READY`, then send `/ping` from another account for a `pong` reply or `/echo hello` for `hello` in the same chat. If `deliveryStatus` is `unknown`, check the recipient’s chat before resending to avoid duplicates.

## 04. Forward messages to a webhook {#examples-webhook}

Point `FB_WEBHOOK_URL` at an HTTPS service authorized to receive messages. The bot and receiver must share a `FB_WEBHOOK_SECRET` of at least 32 bytes when encoded as UTF-8. [04_webhook_bot.py]({{source}}/examples/04_webhook_bot.py) reads `.state/session.enc` by default. Skip `fbchat login` if you already have a valid session.

```bash
python -m pip install "fbchat-v2[encrypted-storage,webhook]=={{version}}"
fbchat bridge install
fbchat login
python examples/04_webhook_bot.py
```

To use Redis, add `redis-storage` to the list of extras at install time and set `FB_REDIS_URL`. Leave that variable unset to run locally without Redis.

Check `/healthz`, `/livez` and `/metrics` at `127.0.0.1:8765`, then send a test message. Verify the [webhook signature](#webhooks) on the receiving end before processing the body. Keep the port private because the same server also accepts `POST /reply`.

## 05. Run commands with BotRouter {#examples-framework}

[05_framework_bot.py]({{source}}/examples/05_framework_bot.py) can reuse the session from example 04 when run from the same directory. Skip `fbchat login` if the session is still valid.

> [!NOTE]
> Set `FB_ADMIN_IDS` to a comma-separated list of IDs before starting the bot. Leaving it empty allows any sender to use `/status` to view connection state and message counts.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat bridge install
fbchat login
python examples/05_framework_bot.py
```

Try `/p`, an alias for `/ping`. The bot starts typing, reacts with 👍 and replies `pong`. Next try `/echo hello`, send a photo or react with ❤️ to exercise the [event handlers](#bot). Use an account outside the allowed list to verify that `/status` reveals no metrics.
