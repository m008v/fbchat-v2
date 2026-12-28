# Protect accounts and data

A bot runs with a personal account’s session and can read content that account receives. Connect only accounts you have permission to manage, agree on scope with participants and restrict which conversations the bot handles.

## Keep keys separate from data {#security-manage-secrets}

- Treat cookies, passwords, one-time codes, session keys, E2EE device state and webhook reply tokens as secrets. Supply them at runtime from a secret manager or a file restricted to the service account.
- Separate session files, keys and device state by account. Exclude `.state/`, `.env`, `config.json`, database copies and logs from Git, images and artifacts.
- Session encryption protects data at rest. Treat a session as exposed if someone obtains both the file and its key. Review [key management](#session-login) and [Docker volumes](#deploy-docker).

## Limit each command’s permissions {#security-least-privilege}

Check both the sender and the destination before replying, downloading files or changing group permissions. Use [allowed_senders and when](#bot-commands) to restrict commands. `WebhookAdapter` registers its own `on_message` callback that runs before the router. Router conditions and a `return` in another callback cannot prevent forwarding.

The bridge decrypts messages on the bot host. Forwarding text to a webhook takes it outside the E2EE conversation. The default adapter can forward all eligible text messages and omits sender and chat IDs from its payload. If only certain chats may be forwarded, filter in your own handler before sending instead of attaching the adapter directly. [Verify the signature](#webhooks-signatures) before processing and limit retention.

## Log enough to diagnose failures {#security-safe-logging}

Record the operation name, exception class, a known error code and the delay before retrying. Use service aliases for [metrics](#observability-metrics). Keep message bodies, personal IDs, headers, credential-bearing URLs and raw HTTP exceptions out of logs.

```python
import logging

from fbchat_v2 import TransportError


def report_failure(error: TransportError) -> None:
    logging.warning(
        "send failed reason=%s retry_after=%s", error.reason, error.retry_after
    )
```

Keep `dataFB` out of debug output as well. Check screenshots, attachments and terminal history before sharing a report.

## Verify connections and downloads {#security-tls-verification}

- Keep TLS verification enabled. Check the system clock, certificate authorities and proxy settings if the handshake fails.
- Use HTTPS for public webhooks. Restrict access to administration endpoints, metrics and Redis to the services that need them.
- Install the matching bridge from [GitHub Releases]({{repo}}/releases/tag/v{{version}}). For a custom executable, check its SHA-256 against a trusted, independent source before running it.

## Prevent duplicate sends and bursts {#security-rate-limiting}

Apply [account and conversation limits](#httpx-limits), filter out the bot’s own messages and honor `retry_after`. When `deliveryStatus` is `unknown`, check the outcome before resending. Stop work when Facebook requests authentication.

## Respond to a suspected session leak {#security-incident}

1. Stop the affected bot and restrict access to exposed logs, artifacts or backups.
2. Revoke the exposed session through the official account settings. Rotate affected keys, including the webhook secret if exposed.
3. Sign in to a clean store, run `fbchat doctor` and test in one restricted conversation.
4. Contact the maintainers privately if you need help. Share only sanitized information.
