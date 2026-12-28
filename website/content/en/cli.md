# CLI and environment variables

The Python package installs `fbchat`. Run `fbchat --help` to see available commands, or use `python -m fbchat_v2.cli --help` if your shell cannot find the executable.

## Common commands {#cli-commands}

| Command | When to use it | Result |
| --- | --- | --- |
| `fbchat --version` | Check the active environment | `fbchat {{version}}` |
| `fbchat init my-bot` | Start in a new directory | A starter bot and a `requirements.txt` pinned to the CLI version |
| `fbchat bridge install` | Prepare for E2EE | Validates an override, reuses a cached file or downloads a matching bridge |
| `fbchat login` | Create or replace a session | Validates and saves an [encrypted session](#session-login) |
| `fbchat doctor` | Check prerequisites | Reports `OK` or `FAIL` for each check |

Success returns `0`. A failed check or operational error returns `1`, invalid syntax returns `2`, and interrupting a running command with `Ctrl+C` or ending input early returns `130`.

## Interpret the doctor report {#cli-doctor}

Run the command from the bot’s working directory and environment. It makes network requests. Set `NO_COLOR` for plain log output. The CLI prints some labels in Vietnamese.

1. **Python** must be {{python}} or later. Reactivate the correct environment if needed.
2. **Go bridge** checks the file, its SHA-256 and execute permission. Check [binary resolution order](#e2ee-setup-binary-resolution-order) if it finds an unexpected path.
3. **Meta HTTPS** checks TLS connectivity to `www.facebook.com`. Resolve DNS, certificate or [proxy](#httpx-proxy) failures before assuming the session expired.
4. **Phiên Facebook (HTTP)** validates the saved Facebook session with Meta. This check cannot verify a session if the network check failed.
5. **Cookie cho bot mẫu** checks the starter bot cookies after successful HTTP validation. The bridge requires `c_user`, `xs`, `datr` and `fr`.

> [!NOTE]
> Even if every check returns `OK`, wait for [listener readiness](#e2ee-listener) to confirm the E2EE handshake. HTTP-only applications can run without a bridge.

## Session and connection settings {#cli-environment}

Supply variables through the process environment or your service’s secret store. The CLI does not load `.env` files automatically. Restart the relevant process after changing its environment.

| Variable | Scope |
| --- | --- |
| `FB_SESSION_FILE`, `FB_SESSION_KEY` | Path and Fernet key for the [encrypted session](#session). The starter bot shares the CLI settings |
| `FB_COOKIES` | Cookies for `EnvSessionStorage` and examples 01 through 03. `doctor` reads the CLI session file |
| `FB_HTTP_PROXY` | Proxy for `login`, `doctor` and bots passing it to their transport. `bridge install` uses separate download settings |
| `FBCHAT_E2EE_BIN` | Bridge executable path, also used by `bridge install` |
| `FBCHAT_E2EE_SHA256` | Trusted SHA-256 of the selected executable |

## Bot and example settings {#cli-bots}

| Variable | Consumer and purpose |
| --- | --- |
| `FB_CHAT_JID` | The [starter bot](#first-bot-chat) and example 03 select an E2EE conversation |
| `FB_THREAD_ID` | Examples 01 and 02 select an MQTT group by numeric ID |
| `FB_ADMIN_ID` | Example 02 checks one administrator’s ID |
| `FB_ADMIN_IDS` | Example 05 reads a comma-separated list of IDs |
| `FB_WEBHOOK_URL`, `FB_WEBHOOK_SECRET` | Example 04 sends events to this URL and signs them with the shared secret |
| `FB_REDIS_URL` | Example 04 optionally relays replies between workers through Redis |

Admin variables only take effect when the bot checks the sender. Review [per-command permissions](#bot-commands) before letting a bot modify a group.
