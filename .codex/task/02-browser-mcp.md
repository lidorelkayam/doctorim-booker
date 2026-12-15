# 02 Browser availability MCP

**Depends on** 01.

Wrap the observed Playwright flow in `mcp_servers/browser.py` and expose typed availability and session outcomes. Reuse the verified booking URL and widget from `doctorim_watch.py`. Create one browser session for the application lifetime. Keep the stdio MCP connection open across calls. Allow a test page or browser fake in tests without redirecting a production session.

Use the [Browser MCP result contract](../spec/doctorim-browser.md).

## Acceptance

- An MCP client can list and invoke the availability tool over stdio.
- Tests distinguish `login_required`, `no_slots`, and `unknown_screen`. An unknown screen cannot be reported as a confirmed slot or an SMS challenge.
- The tool exercises Maccabi, under 18, and regular appointment. It handles the known informational message without altering any existing appointment.
- A live check can reach the observed no-slots state when a signed-in session is available. Record observed controls and redact patient data.
