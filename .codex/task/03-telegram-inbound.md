# 03 Telegram inbound and pairing

**Depends on** 01.

Add `telegram.py` with asynchronous Bot API `getUpdates`, bounded transport retries, and a pairing mode. Display an expiring one-time pairing code in the local terminal. Store the verified Telegram account and private chat IDs locally. Deliver typed, authorized messages to an injected async queue or callback. Track update IDs so a delivered update can be recognized on replay.

Follow the [Telegram specification](../spec/telegram.md).

## Acceptance

- A fake Telegram response from the paired account and private chat reaches the injected consumer once.
- A different sender, another chat, or a wrong or expired pairing code cannot activate a command.
- Pairing and regular polling use one consumer for the bot token at a time.
- Tests cover authorization and repeat delivery. Logs omit raw OTPs and bot tokens.
