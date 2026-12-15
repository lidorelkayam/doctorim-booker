# 10 Live availability discovery

**Depends on** 09. A live available slot is required for full acceptance.

Use authenticated dry run to reach the regular pediatric availability screen. Capture sanitized evidence of how dates, times, identification of the earliest slot, the review stage, and the final action appear. Inspect the live flow through the safe preview boundary. Save minimal redacted fixtures for the verified controls and implement typed parsing of candidate slots. Record any unresolved behavior around the final action and confirmation.

## Acceptance

- A live path confirms the relevant selectors and how the earliest slot is determined. No real booking is sent during discovery.
- A fixture with several available times produces the correct earliest future slot in `Asia/Jerusalem`.
- A stale date, unknown screen, wrong route, or incomplete list cannot produce an actionable booking candidate.
- If the live flow still reports no availability, record the blocker and keep the dry-run path usable. Leave final submission unavailable until the required site behavior is verified.
