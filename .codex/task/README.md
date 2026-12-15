# Implementation tasks

Read the [specification](../spec/doctorim-booker.md) first. Each task lists its dependencies and acceptance criteria. Update this table as tasks are implemented and verified. Keep credentials and patient data out of records and fixtures.

| Task | Depends on | Status |
|---|---|---|
| [01 Package and configuration](01-package-and-config.md) | — | Implemented and verified |
| [02 Browser availability MCP](02-browser-mcp.md) | 01 | Implemented and tested with fakes. Live verification pending. |
| [03 Telegram inbound and pairing](03-telegram-inbound.md) | 01 | Implemented and tested with fakes |
| [04 Telegram notifications MCP](04-notifications-mcp.md) | 03 | Implemented and tested with fakes |
| [05 Intent parser](05-intent-parser.md) | 01 | Implemented and tested with fakes |
| [06 LangGraph and checkpoints](06-graph.md) | 02, 04, 05 | Implemented and tested with fakes |
| [07 Queue, timer and cancellation](07-runner-and-cancellation.md) | 03, 06 | Implemented and tested with fakes |
| [08 SMS browser tools](08-browser-login.md) | 02 | Implemented and tested with fakes |
| [09 Telegram reply and graph resume](09-otp-resume.md) | 04, 07, 08 | Implemented and tested with fakes |
| [10 Live availability discovery](10-live-slot-discovery.md) | 09 | Slot selection tested with typed fixtures. Live sign-in and an available slot pending. |
| [11 Final booking and reconciliation](11-booking.md) | 07, 10 | Blocked on verified live slot, submit, and confirmation controls. Final submission unavailable. |
| [12 End-to-end dry run and runbook](12-integration.md) | 09 for dry run, 11 for auto | Runbook and offline coverage complete. Authenticated live dry run pending. |

Dry-run integration can finish while tasks 10 and 11 are waiting on a live slot. Record what was observed and the exact blocker when applicable.

## Verification for tasks 01 and 02

- The package installs on Python 3.11. Both entry points show help without credentials. Configuration tests cover defaults, overrides, and missing credentials. Git ignore rules were checked for a local `.env`, SQLite files, and the default Chromium profile.
- The stdio test lists `check_availability` and calls it twice on the same browser session. Fakes cover the login form, explicit no-slots marker, blocking notice, unknown screens, and browser errors.
- The browser flow uses the verified watcher controls `קביעת תור`, `קופת חולים מכבי`, `מתחת לגיל 18`, and `תור רגיל`. For the observed informational notice (`#question_ZakautMessageBlock`), `להמשך` advances to the age question. `#question_NoFreeAppoints` establishes the no-slots outcome. This implementation still needs a live dry-run check with a signed-in Doctorim session and a graphical Playwright Chromium browser.

For local development, install the package and Playwright Chromium. Run `doctorim-booker --once` for a read-only check using the saved session. Configure an MCP client to launch `doctorim-browser-mcp` over stdio, then call `check_availability`. For a first sign-in, keep the MCP connection open, sign in manually in the browser, and call the tool again. The default profile is the ignored `.browser-profile/`. If overriding the profile path, keep it outside version control and use only one process per profile.

## Telegram pairing

Set `DOCTORIM_TELEGRAM_ENABLED=true` and `TELEGRAM_BOT_TOKEN` in your local `.env`. Run `uv run --no-sync doctorim-booker --pair-telegram`, then send the displayed `/pair` command to the bot in a private chat within five minutes. Successful pairing stores the bot, sender and private chat IDs in the ignored `.telegram-pairing.json` file.

The listener accepts an async callback or queue's `put` method. Pairing and listening share a per-bot lock. Fake Bot API tests cover authorization, pairing expiry, update replay across polls and restarts, retry limits, and keeping message text and tokens out of logs and pairing state. Live pairing was not exercised.

Repeat pairing to append another verified private chat. The listener accepts exact account/chat pairs, command responses go to the requester, and the primary chat handles scheduled reports and SMS sign-in. The last successfully delivered scheduled status is persisted in SQLite to suppress duplicates across restarts.

## Telegram notifications

Configure an MCP client to launch `doctorim-telegram-mcp` over stdio from the project directory. Its `notify` tool accepts `text` and returns Telegram's `message_id`. The server reads the destination from the local pairing file and runs independently of inbound polling.

After pairing, run `uv run --no-sync doctorim-booker --test-telegram` to send one test message and print its Telegram message ID. Fake tests verify the stdio call, the paired destination, the returned ID, the local test command, and handling of failed delivery. Live delivery was not exercised.

## Intent parsing

The parser accepts one supported monitoring request in English or Hebrew from the authorized-message handler. It checks that the model's structured action matches that request. Examples include `status`, `check now`, `pause monitoring`, and `resume monitoring`. Mixed requests, configuration or tool instructions, and code replies stay local. The runtime can parse `/cancel` and `/cancel <run_id>` without calling the model.

The LangChain adapter calls `ChatOpenAI.with_structured_output` with the strict Pydantic `IntentDecision` model. It reads `DOCTORIM_MODEL` when `DOCTORIM_OPENAI_ENABLED=true` and a key is available. Stubbed and fake API tests verify input filtering, configuration, refusal handling, ambiguous responses, and cancellation. Live OpenAI calls and Telegram dispatch through the runtime were not exercised.

## Booking graph and checkpoints

`doctorim-booker --once` now runs the manual availability graph and writes its checkpoint to the ignored `.doctorim-booker.sqlite3` database. It prints the browser result locally. The runtime graph can keep both MCP connections open and report through the paired Telegram chat. Each check uses its run ID as the checkpoint thread ID.

The graph stores whether scheduled monitoring is enabled and the last check status. Tests reopen the SQLite database, check manual and scheduled runs over fake stdio services, and verify that manual checks stay read-only in auto mode. The timer, Telegram dispatch, and cancellation worker are task 07. SMS routing is task 09. Live availability was not exercised for this task.

## Monitoring runtime

Start the monitor with `uv run --no-sync doctorim-booker --monitor`. When monitoring is enabled in SQLite, it checks at startup and then every 60 seconds by default. Pause is restored from SQLite after a restart. The monitor keeps one browser session open for manual Doctorim sign-in. With Telegram enabled and paired, it sends check results, including `login_required`, to that chat.

Send `status`, `check now`, `pause`, or `resume` from the paired chat. The exact commands also work with the model disabled. `/cancel` targets the active check or the oldest queued check when idle. `/cancel <run_id>` selects a particular queued or active check. Cancellation skips a queued browser call or takes effect after an active call reaches its next safe boundary. A cancelled check leaves the previous availability status intact. Automated SMS and final booking remain in later tasks.

Fake tests verify the timer, paired-message dispatch, coalescing, pause and resume, cancellation while a browser call is in flight, and the shared cancellation and submission gate. No live monitoring run was started during verification.

## Browser SMS tools

The Browser MCP exposes `prepare_login` and `verify_login`. The private browser subprocess can be launched with `--runtime-auth` to expose `submit_login_code` and `cancel_login` to the runtime. With both `DOCTORIM_PATIENT_ID` and `DOCTORIM_PATIENT_PHONE` configured locally, that process can start SMS from the known form. With both blank, start SMS manually in the open browser.

The login configuration also accepts `DOCTORIM_PATIENT_PHONE_NUMBER` when `DOCTORIM_PATIENT_PHONE` is blank.

SMS screen detection uses the form, input, and submit classes identified in Doctorim's public JavaScript. Fake browser tests cover discovery after SMS dispatch and on the subsequent availability check. Live code submission is pending.

If SMS preparation fails, the monitor reports a fixed reason for the route, field, or confirm control. A timeout after clicking the SMS request can still recover if the verified code form appears. Fake tests cover that recovery without sending a duplicate request.

The browser waits up to 60 seconds for the SMS code field after requesting a code. The graph allows up to three minutes for the full login preparation call.

Fake tests also cover a same-origin SMS redirect, verification and submission on the recorded path, and rejection after navigation to a different path or origin. A live dry-run attempt with an isolated browser reached Doctorim sign-in and stayed on the original booking route without showing the expected code field. The live redirect remains unverified.

A live public-page check confirmed the signed-out form at the booking URL, including the `passport` and `phone` inputs and SMS request button. It used a fresh browser profile and entered no credentials. Fake Browser MCP tests verify one SMS request per attempt, code-form visibility and editability, session and challenge matching, expiry, rejection, cancellation, and the return to the doctor's booking flow. No live SMS was requested or submitted. The Telegram reply and graph handoff are task 09.

## SMS handoff and booking discovery

The monitor parks one check for a verified Doctorim SMS challenge. Its child graph checkpoints only safe challenge metadata. The runtime matches Telegram replies to the paired sender and original prompt, submits through the private Browser MCP, and resumes the same run after verification. Other checks wait for the browser; status and cancellation still work. Restart expires an abandoned prompt.

The Telegram handler now uses the command recognizer exported by the intent module. The offline SMS handoff test verified that a valid reply resumes the parked run and that SMS codes stay out of model input.

The bot acknowledges matching SMS replies and explains when to reply to the active prompt or start a new check. These messages omit the code.

The initial SMS prompt uses Telegram's reply composer. Offline tests verify the Bot API payload and the matching reply flow.

The listener also queues a standalone six-digit code sent after the prompt in the paired chat. Offline tests exercise the listener, worker verification, and graph resume with a standalone code.

A live read-only check with the saved browser profile returned `login_required` at the verified Doctorim route. That check neither requested SMS nor submitted a booking. The earlier standalone watcher observed `#question_NoFreeAppoints` on the authenticated route. The current implementation still needs a signed-in dry run. An available slot is required to observe actual slot, review, submit and confirmation controls. The typed selector is tested with simulated complete, stale, ambiguous and incomplete lists. No live slot fixture was fabricated and final submission remains unavailable.

The [runbook](../../README.md) covers installation, pairing, monitored and one-shot checks, Telegram commands, SMS replies, and restart recovery.
