# Frequently asked questions

Choose an integration before writing your bot. If you already have a specific error, go to [Troubleshooting](#errors).

## Do I need to create a Facebook app? {#faq-account}

[Your first bot](#first-bot) uses a personal account session. This flow requires no Facebook app registration. It uses an unofficial API that may change when Meta updates its services. Review the applicable terms and test with consenting participants.

## Should I choose MQTT, E2EE or MessengerBot? {#faq-channel}

- Use [MQTT](#mqtt) for regular messages when you want to handle the queue and connection yourself.
- Use the [E2EE listener](#e2ee-listener) when you need raw events and control over the bridge.
- Use [MessengerBot](#bot) to organize commands, permissions and event types with a router. This framework uses the Go bridge.

## Do I need Go on the bot host? {#faq-go}

You can run a [prebuilt executable](#e2ee-setup-method-1-auto-install-cli-or-pre-built-binaries) on a supported platform without installing Go. You only need Go to compile from source. Regular HTTP and MQTT operations run directly in Python.

## Which ID keeps a reply in the group? {#faq-ids}

For MQTT, `replyToID` identifies the destination and `userID` identifies the author. For E2EE, `data.chatJid` is the destination and `data.senderJid` identifies the author. To quote the original message, also pass the message ID following the [regular](#send-reply) or [E2EE](#e2ee-listener-sending-replying-e2ee-messages) example.

## Can I send messages without writing a listener? {#faq-send}

Yes. Use [SendAPI](#send) for regular messages or [E2EESendAPI](#e2ee-listener-delivery-status) for encrypted messages. If an E2EE listener is already running, pass `listener=` to reuse its connection. Close standalone senders after use.

## Can multiple workers share one session? {#faq-workers}

With [BotManager](#deploy-workers), use shards to distribute accounts and Redis to coordinate ownership. Only one worker should hold an account at a time. Local encrypted session files are intended for a single process. A Redis session store alone does not coordinate listeners.

## What can I test before signing in? {#faq-offline}

You can [verify imports](#install-check-import-capability), generate a starter bot, run the [test suite](#quality) and check the local bridge RPC handshake. To confirm that Meta accepts a session and the bot receives real messages, sign in and use an authorized test chat.
