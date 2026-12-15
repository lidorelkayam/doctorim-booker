# Telegram

Keep Telegram connectivity in `telegram.py`. The main process runs a `getUpdates` listener task. A distinct stdio entry point in the same module exposes `notify` as an MCP tool. `notify` uses the paired chat as its destination and returns the actual Telegram `message_id`. The initial SMS prompt requests Telegram's `ForceReply` interface through the optional `force_reply` argument.

Generate a one-time pairing challenge in the local terminal. Accept pairing from a private chat. The first account and chat are the primary pair. Each subsequent pairing appends a verified account and chat to `additional_users` in the same file. Check both fields on incoming messages. Command responses go to the requesting paired chat. Scheduled reports and SMS prompts go to the primary chat, and the primary account handles SMS codes. Use one update cursor for the bot and store the last successfully reported scheduled status to suppress consecutive duplicates across restarts. Keep credentials in the ignored local `.env` and placeholders in `.env.example`.

## Commands

| Intent | Behavior |
|---|---|
| `status` | Report the last check and current monitoring state. |
| `check_now` | Enqueue a read-only browser check. |
| `pause` / `resume` | Update the timer's monitoring state. |
| `/cancel` | Request cancellation of the active or selected run via the runtime control path. |
| `unsupported` | Reply with the available commands. |

Send authorized ordinary text to the intent parser and validate its structured response against the allowed set. Resolve `/cancel` and replies containing login codes in runtime handlers. Queue a verified code reply as an in-memory `AuthReply` for the worker. Keep credentials and raw OTP text away from model input, logs, and durable event storage. Route messages resembling a code outside an active challenge away from model interpretation.

- [Telegram Bot API](https://core.telegram.org/bots/api)
