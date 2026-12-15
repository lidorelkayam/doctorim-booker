# 12 End-to-end dry run and runbook

**Depends on** 09 for dry run and 11 for auto mode.

Exercise the full application with controlled Telegram, model, and browser behavior, then perform a live dry run against Doctorim with the authorized account. Document installation, `.env`, local pairing, one-shot and scheduled commands, monitoring controls, SMS reply flow, and recovery after restart. Describe which live behavior was observed separately from simulated coverage.

## Acceptance

- Offline integration coverage includes manual status and check, timer, interruption and reply, cancellation, and resumption with the correct thread.
- A real dry run reaches the actual availability screen and reports its observed state. It never submits a booking.
- The README clearly documents how to launch, pair, use, and stop the local runner. It names any live availability blocker affecting auto mode.
- The original watcher is preserved until the new dry-run path demonstrates equivalent monitoring behavior.
