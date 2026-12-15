# 07 Queue, timer and cancellation

**Depends on** 03 and 06.

Put the timer, Telegram listener, shared async event queue, and one graph worker under `main.py`. Coalesce duplicate scheduled ticks and expose status, pause, resume, and cancellation. Keep the cancellation fast path responsive while the worker awaits a bounded browser call. Use a per-run cancellation event and guard the final booking transition in the same state synchronization mechanism.

## Acceptance

- Concurrent timer and manual events never use the browser at the same time.
- Pause prevents scheduled checks and resume re-enables them. Status works while paused.
- A queued or in-progress read-only run can be cancelled, with the latter stopping at its next safe boundary.
- `/cancel` is handled by the runtime immediately and distinguished from pausing future checks.
