# LangGraph and runtime

## Components

| Component | Responsibility |
|---|---|
| `main.py` | Start the timer and listener, own the shared in-process `asyncio.Queue`, and run one worker. |
| `graph.py` | Compile the booking `StateGraph`, route trusted browser outcomes and enforce booking policy. |
| `agent.py` | Use `DOCTORIM_MODEL` to interpret authenticated ordinary chat text into an allowed intent. |
| `telegram.py` | Provide the listener and a separate stdio entry point for the `notify` MCP tool. |
| `mcp_servers/browser.py` | Serve typed Doctorim operations over a long-lived MCP connection. |
| SQLite | Store workflow checkpoints, monitoring status, last result and booking-attempt state. |

## Booking graph

```mermaid
flowchart TD
    Start["Run check"] --> Check["Check Doctorim"]
    Check --> Route
    Route{"Browser outcome"} -->|login_required| Login["Prepare login"]
    Login --> LoginResult{"Login outcome"}
    Route -->|otp_required| SMS["handle_sms"]
    LoginResult -->|otp_required| SMS
    LoginResult -->|authenticated| Check
    LoginResult -->|other| Report["Report result"]
    SMS -->|verified| Check
    SMS -->|expired or cancelled| Report
    Route -->|slots found| Decide["Apply booking policy"]
    Decide --> Report
    Route -->|no slots or other result| Report
```

`Check Doctorim` returns availability when the browser session is already authenticated. `Prepare login` can return `authenticated` if it verifies an already-signed-in browser. `authenticated` from that step leads back to the booking check. `login_required` means the patient ID and phone form is visible. Enter `handle_sms` exclusively after either browser operation returns `otp_required`. That outcome requires positive evidence that Doctorim is displaying the SMS code input in the current browser session. A pending login, a submitted SMS request, a timeout or an unknown page is insufficient to take that edge. Report such a status or wait for the user's browser action as appropriate.

The parent `BookingState` contains the check ID, source, typed browser result, booking phase and booking result. The typed browser result may carry an opaque browser session ID and safe input metadata needed by the next action. `handle_sms` is one node in this graph and invokes a child `StateGraph(SmsAuthState)` with an explicit input/output adapter. The wrapper only maps data and invokes the child, so replay from an interrupt stays free of browser actions. The SMS state and lifecycle are defined in the [SMS specification](sms-auth.md).

## Events and checkpoints

- Use a new `run_id` for each scheduled or manual check. Reuse it as the LangGraph `thread_id` for its initial call and any resume calls.
- Share one `asyncio.Queue` between the timer, Telegram listener and worker. Only the worker invokes the graph or acts on the shared browser. While an interruption is pending, the worker returns to the queue. Status and cancellation remain available, and new browser work waits for the SMS session to be released.
- Check every 300 seconds and coalesce redundant pending checks. `pause` prevents future scheduled checks and `resume` restores them. `/cancel` requests cancellation of the active or identified run through a runtime control path.
- Keep model interpretation separate from browser routing. The model receives authorized command text and returns a supported intent. Read-only `check_now` stays read-only in every booking mode.
- Keep browser handles, raw page contents, OTP events and secrets out of checkpoints. On restart, verify whether the browser session still owns an open challenge before attempting to resume.

## References

- [LangGraph subgraphs with separate state schemas](https://docs.langchain.com/oss/python/langgraph/use-subgraphs)
- [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
- [OpenAI GPT‑6.2 Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol)
