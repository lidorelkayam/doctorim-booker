# SMS authentication

## Separate state and entry condition

`handle_sms` is one node of the booking graph. It invokes a child `StateGraph(SmsAuthState)`. Create this child state only after the [Browser MCP](doctorim-browser.md) returns `otp_required` for the current session. A browser result of `login_required` routes to login preparation in the parent graph. The SMS request happens before entering the child. Browser errors and unrecognized screens follow the normal reporting path.

```python
from typing import Literal, NotRequired, TypedDict

SmsOutcome = Literal["verified", "expired", "cancelled"]

class SmsAuthState(TypedDict):
    browser_session_id: str
    expires_at: float
    outcome: NotRequired[SmsOutcome]
```

The wrapper maps the browser session and challenge deadline into the child. When the site supplies no deadline, use a bounded local challenge deadline recorded when the code screen was first observed. Return only the authentication outcome to the parent. Keep the LangGraph `thread_id` in run configuration and the Telegram correlation record in worker-owned memory. The secret code stays in the runtime event only.

## Worker handoff

1. The child calls `interrupt()` to wait for a verified login outcome. The parent's `ainvoke()` returns the interrupt to the worker. Preserve the original `thread_id` and browser session. Never request another SMS from the interrupt node or its wrapper.
2. The worker sends one prompt via `notify` for this live challenge. Register `(chat_id, prompt_message_id) → {thread_id, browser_session_id, allowed_sender_id, expires_at}` using the actual Telegram message ID. Then return to `await queue.get()` in the normal worker loop.
3. The Telegram listener passes authorized messages to the runtime callback, which queues potential codes as in-memory `AuthReply` events. Each event includes the message ID and the optional reply target. The worker resolves the event after dequeueing, so a fast message can wait in the queue while the worker records the prompt mapping.
4. The worker checks the sender, chat, deadline, and active browser session. An explicit reply must target the active prompt. A regular six-digit message must have a Telegram message ID newer than the prompt. The worker submits the code directly through Browser MCP, consumes each delivered event once, and discards the code after the attempt. Keep the same challenge pending for a bad code only while the verified site form still allows retries.
5. When Browser MCP verifies login, resume the original parent call using `graph.ainvoke(Command(resume={"login_verified": True}), config={"configurable": {"thread_id": thread_id}})`. The child returns `verified`, and the parent returns to availability checking. For expiry or cancellation, invalidate the association and resume with the corresponding terminal outcome so the child and parent can finish. A new attempt uses a fresh prompt ID.

After a process restart, treat a missing session or missing in-memory challenge binding as an expired challenge. Resume the parked thread with that outcome or end it through the supported graph recovery path. SMS contents, Telegram reply payloads, handles and locally configured identity values stay outside graph checkpoints, model input and logs.

| Example | Result |
|---|---|
| Thread `42` returns the login interrupt | Worker owns thread `42` and a live browser session. |
| Telegram returns prompt `567` in chat `91` | Worker records `(91, 567) → thread 42` and returns to its queue. |
| The listener receives a reply to `567` | It queues an `AuthReply` event. |
| The worker gets that event | It finds `42`, uses its browser session and resumes `42` after successful login. |

- [LangGraph interrupt and resume](https://docs.langchain.com/oss/python/langgraph/interrupts)
