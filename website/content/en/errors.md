# Troubleshooting

Pick the symptom that matches your situation. For a generated bot, run [fbchat doctor](#cli-doctor) in the directory containing `bot.py` first. Redact private paths, IDs and credentials before sharing output.

## The shell cannot find fbchat or Python cannot import fbchat_v2 {#errors-install}

Run `python -m fbchat_v2.cli --version`. If it prints `fbchat {{version}}`, check `PATH` and activate the environment containing the CLI. If the import also fails, run `python -m pip show fbchat-v2` and [install with the same interpreter](#install-pypi). Rename local files that shadow the module.

## The session key is missing or decryption fails {#errors-key}

1. Check the working directory, operating system user and resolved `FB_SESSION_FILE` path. In Docker, inspect both the session and key volumes.
2. Restore the original key from its backup. If you supplied `FB_SESSION_KEY` before, supply the same value to this process. A new key cannot open the old file.
3. If recovery is impossible, preserve the original file separately. Point `FB_SESSION_FILE` to a new path, provide a valid key or let the CLI manage it, then [sign in again](#session-login). Revoke the old session if you suspect exposure.

## dataGetHome returns None, raises ValueError or reports auth_required {#errors-session}

Check the session source. `fbchat login` writes an encrypted file, while `EnvSessionStorage` reads an environment variable. For `ValueError`, check the [cookie format](#session-from-cookies-to-datafb) and account without printing any values. If the network works and Facebook requests authentication, stop the listener, complete verification in the official interface and open a new transport. If parsing consistently misses fields, record their names and the package version for a [bug report](#community-report).

## The bridge fails to start or reports a digest or version mismatch {#errors-bridge}

Compare `fbchat --version` with the bridge tag and check your CPU architecture. Look for stale `FBCHAT_E2EE_BIN` and `FBCHAT_E2EE_SHA256` overrides. For a release binary, remove outdated overrides and run `fbchat bridge install`. For a local build, [run the RPC check](#e2ee-setup-method-2-compile-from-source). Stop if the checksum still fails.

## Doctor passes but /ping gets no pong {#errors-ping}

1. Run `python bot.py` and wait for `E2EE sẵn sàng.`, the CLI’s readiness message. If asked to set `FB_CHAT_JID`, set it and restart.
2. Send exactly `/ping` from **another account** in the selected chat. [Compare chatJid](#first-bot-chat) with your configuration. A `senderJid` or numeric MQTT group ID identifies something else.
3. Check that the bot gets an `e2eeMessage` with both message and sender IDs. For a router, also check `allowed_senders` and route conditions.
4. If the bot sent a reply without confirmation, [check the conversation](#errors-unknown) before trying again.

## There is a messageId but deliveryStatus is unknown {#errors-unknown}

The bridge has insufficient evidence to confirm delivery. The message may have arrived. Mark the operation as pending, inspect the conversation and avoid automatic resends. With `E2EESendAPI`, also check `uncertain` and `payload.deliveryStatus`. [Distinguish an ACK from a read receipt](#e2ee-listener-delivery-status).

## MQTT misses messages or repeatedly reconnects {#errors-mqtt}

Compare `droppedMessages` before and after a burst. An increase points to a slow consumer. Code `100` concerns the server’s sync queue. Inspect `connection_status` and [respond to the current state](#mqtt-reconnectpolicy-connectionfailure). For E2EE `device_state_lost`, review the [device lifecycle](#e2ee-listener-recovery) before starting another listener.

## Timeouts, TLS failures, SOCKS5 or send limits {#errors-network}

Check basic connectivity and [proxy settings for each channel](#httpx-proxy). If only MQTT fails, check which schemes Paho accepts. For `local_rate_limited` or `rate_limited`, pause the queue according to `retry_after`. If a write times out, verify its effect before retrying.

## A webhook returns 401, 410 or 503 {#errors-webhook}

- For `401`, check the signature, signing purpose, timestamp and original body bytes. [Verify before parsing JSON](#webhooks-signatures).
- For `410`, the token is no longer usable. Do not replay it.
- For `503`, use the error code to distinguish `not_ready` from `storage_unavailable`. Inspect [readiness](#observability-probes) and [Redis](#webhooks-redis) before deciding whether to retry.
