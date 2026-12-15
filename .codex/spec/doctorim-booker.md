# Doctorim Booker

## Goal

Check Doctorim every minute by default for the earliest regular appointment with Dr. Moshe Haytzik through Maccabi for a patient under 18. Accept monitoring commands from a paired Telegram chat. Default to simulation. In auto mode, book one eligible slot, verify the resulting appointment, notify the user, and stop the monitor.

## Specification index

| Specification | Scope |
|---|---|
| [LangGraph and runtime](runtime.md) | Booking graph, conditional routes, state, worker queue and persistence |
| [Doctorim Browser MCP](doctorim-browser.md) | Verified screens, browser outcomes, session ownership and availability |
| [Telegram](telegram.md) | Pairing, authorization, commands and notifications |
| [SMS authentication](sms-auth.md) | Separate `SmsAuthState`, conditional subgraph, interrupt and reply correlation |
| [Booking and verification](booking.md) | Dry run, earliest slot, final submission, cancellation and reconciliation |

Read the [task index](../task/README.md) for implementation order and acceptance criteria. Use `doctorim_watch.py` as the standalone reference for the observed site controls. The live simulation reached the correct booking route and the explicit no-slots screen. Verification of the slot, review and confirmation screens requires a live available slot.
