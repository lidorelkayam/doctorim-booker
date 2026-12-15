# 11 Final booking and reconciliation

**Depends on** 07 and 10.

Add the deterministic booking node and the narrowly scoped submit and confirmation tools only for the verified Doctorim flow. Recheck the slot, enforce auto mode and the request source, and persist `SUBMITTING` before dispatch under the cancellation guard. Verify the actual result and stop monitoring after success. Reconcile timeout and restart cases against the existing appointment record or another verified authoritative confirmation.

Follow the [booking specification](../spec/booking.md).

## Acceptance

- Dry run and manual checks cannot submit. A simulated auto run submits the validated earliest slot exactly once.
- Cancellation before the dispatch boundary prevents submission. Cancellation after dispatch goes through verification.
- An ambiguous submit response enters reconciliation. A restart cannot blindly resubmit the same attempt.
- Verified success is recorded before notification. Retrying a failed notification cannot resubmit the appointment.
- Any final control or confirmation that cannot be verified keeps the applicable auto action unavailable.
