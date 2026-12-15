# 09 Telegram reply and graph resume

**Depends on** 04, 07, and 08.

Implement the [SMS handoff](../spec/sms-auth.md) as `handle_sms` in the parent graph and a child `StateGraph(SmsAuthState)` with a separate checkpoint schema. Create the child state only after the browser reports `otp_required`. Keep credential preparation in the parent and `interrupt()` inside the child. The wrapper maps safe inputs and outputs only.

When `ainvoke()` returns an interrupt, the worker sends a prompt, registers `(chat_id, prompt_message_id)` with the pending `thread_id` and browser session, and returns to the queue. The listener enqueues `AuthReply` with reply metadata and code. The worker validates and consumes that event, invokes the restricted browser login method, then resumes the matching thread with the verified result only.

## Acceptance

- Tests show that the parent enters `handle_sms` only for `otp_required`. `login_required`, `no_slots`, `unknown_screen`, and an unconfirmed SMS request leave `SmsAuthState` uninitialized.
- An automated test shows that the nested `interrupt()` returns from the parent's `ainvoke()`, the worker handles status in the meantime, and verified resume returns to the availability check in the same thread.
- Given a fake prompt mapping `(91, 567) → thread 42`, a valid reply to `567` or a standalone six-digit message sent after `567` resumes `42` once. Replies to another message, older standalone messages, wrong chats, replays, expired challenges, and cancelled runs cannot resume it.
- A fast reply queued before registration is matched after the worker completes registration.
- An invalid code keeps a valid challenge pending. A replaced or expired browser session invalidates the challenge.
- Tests confirm OTP material stays out of model input, checkpoints, logs, and the resume payload. Resuming the graph does not request a second SMS.
