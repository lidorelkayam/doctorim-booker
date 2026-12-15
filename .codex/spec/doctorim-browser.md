# Doctorim Browser MCP

## Verified site behavior

Use the booking URL in `doctorim_watch.py` with `status=appoint&mmb=2`. Availability comes from the authenticated booking flow. The public Doctorim profile can display a date outside the Maccabi pediatric route.

The observed route is `קביעת תור` → `קופת חולים מכבי` → `מתחת לגיל 18` → `תור רגיל`. When `#question_ZakautMessageBlock` displayed an informational message about the quarter, `להמשך` led to the age question. The page also displayed a notice about new patients. Preserve eligibility checks and surface blocking notices. The live regular pediatric route returned `#question_NoFreeAppoints`.

The signed-out page displayed patient ID and phone inputs and `שלחו לי קוד לנייד`. Doctorim's public JavaScript identifies the SMS form as `.JS-otp-code-form`, the field as `.JS-otp-code-field`, and the submit control as `.JS-otp-code-submit`. The submit control starts disabled and is enabled by entering the code. A verified login returned to this doctor's booking flow. The standalone watcher contains the observed route and widget selectors.

## Browser outcomes

| Result | Evidence or meaning |
|---|---|
| `login_required` | Doctorim shows its patient ID and phone form. |
| `otp_required` | In the same live browser session and verified Doctorim origin, the SMS form shows a visible and enabled `.JS-otp-code-field` for the active login attempt. Return the opaque session identifier and challenge deadline if the site provides one. |
| `authenticated` | The browser verifies access to the signed-in Doctorim booking flow. |
| `no_slots` | The authenticated flow exposes `#question_NoFreeAppoints`. |
| `slots_found` | The authenticated flow exposes typed, verified dates and times for eligible slots. Enable parsing after observing the real controls. |
| `unknown_screen` | Available evidence does not identify a supported state. |
| `error` | The browser operation failed or timed out. |

A successful click on `שלחו לי קוד לנייד` is only a request to send SMS. Verify the actual input page before returning `otp_required`. A disabled input, wrong origin, unrelated page or request timeout cannot produce that result.

## Runtime contract

Run as a stdio MCP in a long-lived child process. Maintain one Playwright browser context and one owner of an active login. A challenge reserves the browser session until completion, expiry or cancellation. Tool responses contain structured evidence and appropriate status, with raw browser content and patient details kept outside the model path.

Use locally configured patient ID and phone to initiate login when enabled. Without that configuration, allow the user to start login directly in the open browser. Initiate a particular SMS challenge once. After the monitor dispatches the request, Doctorim can move the SMS form to another path on the same origin. Bind OTP submission to the verified form and path in that session. Verify successful sign-in on the original booking route.

- [LangChain MCP adapter](https://github.com/langchain-ai/langchain-mcp-adapters)
