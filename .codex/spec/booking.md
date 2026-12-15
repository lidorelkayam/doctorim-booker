# Booking and verification

Start with `BOOKING_MODE=dry_run`. Manual `check_now` stays read-only regardless of the scheduled booking mode. Discover the real slot, review, submit and confirmation controls on the authenticated Doctorim route before exposing auto submission.

A slot must expose a precise future date and time for the verified doctor, clinic, insurance plan, age group and appointment type. Resolve pagination or sort order before identifying the earliest slot. Compare times in `Asia/Jerusalem`. Use the booking flow for availability and preserve the site's eligibility constraints.

For auto booking, revalidate the earliest candidate just before the final action. Persist the attempt and atomically check cancellation before entering `SUBMITTING`. If cancellation wins, finish before dispatch. After dispatch, verify the authoritative confirmation or matching appointment record. An uncertain result goes to reconciliation before any retry. After a verified booking, record success, notify the user, and stop scheduled monitoring. Retry notification independently of booking if delivery fails.

Use local fakes or sanitized fixtures for model, Telegram, browser and booking tests. For live discovery, follow the observed journey without submitting a booking. A real available slot is required to verify downstream controls. Document what was observed and keep dry-run functionality usable while live availability is a blocker.
