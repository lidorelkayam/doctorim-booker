# 04 Telegram notifications MCP

**Depends on** 03.

Expose `notify` as a stdio MCP tool from `telegram.py`, reusing the Bot API transport. Bind the destination to the paired chat. Return the Telegram message ID from `sendMessage` so the worker can correlate replies. Keep the notification MCP entry point independent of the polling loop.

## Acceptance

- A test client invokes `notify` over stdio against a fake Telegram API and receives its `message_id`.
- Arbitrary destination parameters are unavailable to callers of `notify`.
- A local test command can send one message after pairing. Real credentials and live network use are optional for automated tests.
