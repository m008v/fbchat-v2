# Your first Messenger bot

Create a bot that replies with `pong` when someone else sends `/ping` in one E2EE chat you choose. You need Python {{python}} or later, an empty working directory and someone to test with.

## 1. Create a Python environment {#first-bot-environment}

Choose your terminal and keep it open for the rest of this guide. If you already activated a project environment, continue to step 2.

<!-- tab:first-unix | macOS / Linux -->
```bash
python3 -m venv .venv
source .venv/bin/activate
```
<!-- tab:first-windows | Windows PowerShell -->
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```
<!-- /tabs -->

## 2. Install {{version}} and create your project {#first-bot-create}

These commands use a prebuilt bridge on Windows x64, macOS and Linux on x64 or ARM64. On Windows ARM64, install the Python package, then [build the bridge](#e2ee-setup-method-2-compile-from-source) and configure its path before running `fbchat bridge install`.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
fbchat init my-bot
cd my-bot
```

The version check should print `fbchat {{version}}`. The bridge installer verifies the binary's SHA-256. The `init` command creates `bot.py`, `README.md`, `requirements.txt` and `.gitignore`. If `my-bot` already exists, use another name or enter the existing project. The CLI refuses to overwrite it.

## 3. Sign in and check the session {#first-bot-login}

```bash
fbchat login
fbchat doctor
```

Enter your account, password and OTP when prompted. The CLI checks the HTTP session and required bridge cookies before saving. Resolve any [doctor check failures](#cli-doctor) before you continue. This step does not establish an E2EE connection.

## 4. Choose a test chat {#first-bot-chat}

Use the conversation’s `chatJid`, which can differ from the sender’s `senderJid`. **If you know the JID, skip to step 5.** Otherwise, save this as `find_chat.py` next to `bot.py`. It uses the CLI session, prints a JID only when it receives the test command over E2EE and sends no messages.

```python
import asyncio
import os

from fbchat_v2 import BotContext, MessengerBot, ReconnectPolicy
from fbchat_v2._core._session_config import open_session_storage

bot = MessengerBot(
    "lookup",
    storage=open_session_storage(),
    proxy=os.getenv("FB_HTTP_PROXY") or None,
    reconnect_policy=ReconnectPolicy(max_attempts=3),
)


@bot.command("findchat", e2ee_only=True)
async def show_chat(ctx: BotContext) -> None:
    print(ctx.event.target)


async def main() -> None:
    worker = asyncio.create_task(bot.run())
    try:
        while not bot.ready and not worker.done():
            await asyncio.sleep(0.25)
        if bot.ready:
            print("Ready for /findchat")
        await worker
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped")
```

Run `python find_chat.py` in `my-bot`. When you see `Ready for /findchat`, ask your test partner to send `/findchat` in the intended chat. Read the JID in a private terminal, then stop with `Ctrl+C` before starting the main bot. Keep identifiers and full events private.

## 5. Get your first reply {#first-bot-run}

Replace `YOUR_CHAT_JID` with the JID you just obtained. Set the variable in the same terminal that runs Python.

<!-- tab:run-unix | macOS / Linux -->
```bash
export FB_CHAT_JID='YOUR_CHAT_JID'
python bot.py
```
<!-- tab:run-windows | Windows PowerShell -->
```powershell
$env:FB_CHAT_JID = 'YOUR_CHAT_JID'
python bot.py
```
<!-- /tabs -->

Ask the other account to send exactly `/ping`. Expect a single `pong` reply. The bot ignores its own messages and other chats. Without `FB_CHAT_JID` it only listens. If there is no reply, follow the [diagnostic steps](#errors-ping).

> [!NOTE]
> This starter implements only `/ping`. To add commands, see [BotRouter](#bot) and the [five examples](#examples). Reuse your session by running from the same directory with the same key. [Session storage](#session).
