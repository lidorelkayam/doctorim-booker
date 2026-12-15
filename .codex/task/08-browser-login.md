# 08 SMS browser tools

**Depends on** 02.

Add typed methods to the Browser MCP for preparing login, verifying the current login state, and submitting an SMS code. Use the verified Doctorim form and retain the exact window through completion. Optionally accept local `.env` patient ID and phone configuration for initiating SMS; otherwise support starting SMS manually in the open browser. Keep the OTP submission method private to the runtime and validate that the session is on the expected form before entering it.

Follow the [Browser MCP specification](../spec/doctorim-browser.md). Only return `otp_required` after positively identifying the active code input on the verified Doctorim page in that session.

## Acceptance

- Tests exercise the known signed-out, waiting-for-code, invalid-code, and successfully signed-in states.
- Tests prove that an initial login form, an SMS request without a visible code field, a timeout and an unknown screen do not return `otp_required`.
- A challenge cannot cause duplicate SMS requests when a node or check is retried.
- The code is accepted only for the owning browser session and never appears in logs or tool error text.
- The authenticated state is verified at the expected Doctorim booking flow before reporting success.
