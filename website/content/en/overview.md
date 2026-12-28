# Build a *Messenger bot* with **Python**.

Use `fbchat-v2` to handle events, reply to messages and manage groups from a personal account. Start with a bot that answers `/ping` in one chat you choose.

> [!TIP]
> **Choose the right channel.** End-to-end encrypted conversations need the [Go bridge](#e2ee-setup) matching your Python package. HTTP calls and the [standard MQTT listener](#mqtt) work with the base package.

> [!WARNING]
> **This is an unofficial API.** Meta may change the protocol or ask you to verify your account. Use your own session and test in a group whose members have agreed to participate. [Protect your account and session](#security).

## What do you want to build? {#overview-why-choose-fbchat-v2}

- [Run your first bot](#first-bot) Install the CLI, sign in and check for a `pong` reply.
- [Send messages with Python](#send) Choose recipients, attach files and check the result.
- [Receive E2EE messages](#e2ee-listener) Wait for the bridge and handle delivery acknowledgements.
- [Write bot commands](#bot) Organize routes, restrict senders and reuse middleware.
- [Manage a group](#threads) Read chat details, set nicknames and check admin permissions.
- [Deploy a service](#deploy) Run Docker, manage multiple accounts and monitor health.

## Three layers inside the library {#overview-three-layer-architecture}

Start with the public names in `fbchat_v2`. When you need the implementation, use these responsibilities to find the right module.

- **Foundation** Session storage, cookies, HTTP connections and rate limits.
- **Features** Facebook profiles, groups and conversation management.
- **Messaging** Sending, receiving, listeners, the Go bridge and bot commands.
