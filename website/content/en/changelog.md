# Changelog

These 2.4 changes affect bot applications. For older releases and internal changes, see the full [CHANGELOG.md]({{source}}/CHANGELOG.md) in Vietnamese. Read the [migration guide](#migration) before updating a running service.

## v2.4.3 · 28 December 2026 {#changelog-2-4-3}

- `send()` and `send_blocking()` reject invalid attachment IDs and empty attachment lists before sending. Malformed or unsuccessful responses return an error even when they include a message ID.
- MQTT preserves the valid sequence and token pair on stale or malformed sequence numbers. It still forwards valid messages from the packet. Paho 2.x uses callback v2 and Paho 1.6.1 remains supported.
- Stopping an E2EE listener wakes connection waiters. Python closes bridge pipes on shutdown, startup failure and process replacement. Library-created HTTP clients close sockets when SOCKS5 negotiation or TLS through the proxy fails or is cancelled.
- CI runs pytest with `-W error` on Linux and Windows. Runtime dependencies are unchanged.

[Read the release notes]({{repo}}/releases/tag/v2.4.3) · [View the Python package](https://pypi.org/project/fbchat-v2/2.4.3/)

## v2.4.2 · 21 December 2026 {#changelog-2-4-2}

Concurrent E2EE sends keep recipients and message content separate. Regular bridge sends return `unknown` without a matching temporary ID acknowledgement and a server message ID. This release also improved session validation, checksum access in Docker and operation with many listeners.

## v2.4.1 · 15 December 2026 {#changelog-2-4-1}

`E2EESendAPI` gained `async with` and async send methods. MQTT added HTTP CONNECT and SOCKS5 proxies. The router distinguishes delivery, read and playback receipts.

## v2.4.0 · 10 December 2026 {#changelog-2-4-0}

Introduced [BotRouter](#bot), `BotContext`, middleware, [multi-worker webhooks](#webhooks-redis) and [liveness checks](#observability-probes). Expanded [BridgeActions](#bridge-actions) with message and media operations available through `listener.actions`. [Example 05](#examples-framework) combines command and event handlers.
