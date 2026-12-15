# Doctorim Booker

Doctorim Booker monitors availability for regular Maccabi appointments with Dr. Moshe Haytzik for patients under 18. It checks every 60 seconds by default. Telegram can receive status changes, accept commands, and relay Doctorim SMS codes to the browser. Automatic booking is unavailable while live booking screens are being verified.

## Install

Use a Linux desktop with a graphical session and a distribution supported by Playwright. Doctorim Booker requires Python 3.11 or newer. `uv` can install Python 3.11 when creating the virtual environment. Installation needs internet access, and running the monitor needs access to Doctorim and any services you enable. [Playwright system requirements](https://playwright.dev/python/docs/intro#system-requirements) · [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

If `uv` is missing, install it with the command below. Open a new shell and run `uv --version` to confirm it is available on `PATH`. [uv standalone installer](https://docs.astral.sh/uv/getting-started/installation/#standalone-installer)

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Run the remaining commands from the repository root. Install the Python package, its dependencies, and Playwright’s Chromium build. `--with-deps` may request administrator access to install browser libraries. If the libraries are already installed, run `.venv/bin/playwright install chromium`. [Playwright browser installation](https://playwright.dev/python/docs/browsers#install-system-dependencies)

```sh
uv venv --python 3.11
uv pip install --python .venv/bin/python .
.venv/bin/playwright install --with-deps chromium
cp -n .env.example .env
chmod 600 .env
uv run --no-sync doctorim-booker --help
```

For the existing Ubuntu 20.04 setup, install the package with `uv pip install --python .venv/bin/python . 'playwright==1.62.0'` and use `.venv/bin/playwright install chromium`. Ubuntu 20.04 is outside Playwright’s current supported distribution list. Use a supported release for new setups. [Playwright system requirements](https://playwright.dev/python/docs/intro#system-requirements)

## Configure and pair

The example configuration is ready for browser-only monitoring. Edit your local `.env` for the options you need. Environment variables exported in the shell take precedence over values in `.env`.

| Setting | Purpose |
|---|---|
| `DOCTORIM_MODE=dry_run` | Keep the monitor in dry-run mode. Manual checks are read-only in every mode. |
| `DOCTORIM_CHECK_INTERVAL=60` | Seconds between scheduled checks. |
| `DOCTORIM_BROWSER_PROFILE=.browser-profile` | Persistent Chromium profile for the Doctorim session. Use one process per profile. |
| `DOCTORIM_TELEGRAM_ENABLED=true` and `TELEGRAM_BOT_TOKEN` | Enable Telegram and provide the bot token. |
| `DOCTORIM_PATIENT_ID` and `DOCTORIM_PATIENT_PHONE` | Optional. Set the patient ID and phone if the monitor should request an SMS from the verified Doctorim form. `DOCTORIM_PATIENT_PHONE_NUMBER` is also accepted when `DOCTORIM_PATIENT_PHONE` is blank. Leave login credentials blank to start sign-in manually. |
| `DOCTORIM_OPENAI_ENABLED=true`, `OPENAI_API_KEY`, and `DOCTORIM_MODEL` | Optional natural-language interpretation. The exact Telegram commands below work with OpenAI disabled. |

Telegram is optional. To enable it, use `/newbot` with `@BotFather`, put the token in `TELEGRAM_BOT_TOKEN`, and set `DOCTORIM_TELEGRAM_ENABLED=true` in `.env`. Open the bot’s private chat and press **Start**. Run the pairing command, then send the complete `/pair` command printed in the terminal within five minutes. The test command sends a confirmation to the first paired chat. [Telegram bot setup](https://core.telegram.org/bots/tutorial#obtain-your-bot-token)

```sh
uv run --no-sync doctorim-booker --pair-telegram
uv run --no-sync doctorim-booker --test-telegram
```

Keep the ignored local `.env`, `.telegram-pairing.json`, `.browser-profile/`, and `.doctorim-booker.sqlite3` on your computer. The profile retains browser sign-in, and SQLite stores monitor state and check history. The app uses Python’s SQLite library and creates the database automatically.

To add another user, stop the monitor and run `--pair-telegram` again. Have the new user send the displayed code to the bot from their own private chat. The command appends the verified account and chat IDs to `additional_users` in `.telegram-pairing.json`. The first paired chat receives scheduled reports and handles SMS sign-in. Each paired user can issue commands and receives their own command responses.

The [Telegram listener](src/doctorim_booker/telegram.py) checks both the sender’s account ID and the private chat ID before handing a message to the [monitor](src/doctorim_booker/main.py).

## Check or monitor

Run a one-time availability check with `uv run --no-sync doctorim-booker --once`. It prints the result locally and exits. `login_required` means the site needs sign-in, so start the monitor to keep Chromium open.

For automatic availability checks, keep `DOCTORIM_MODE=dry_run` and run:

```sh
uv run --no-sync doctorim-booker --monitor
```

The monitor checks at startup and on the configured interval when monitoring is enabled. It keeps Chromium and Telegram open between checks. Send commands from the paired private chat:

| Message | Effect |
|---|---|
| `status` | Report whether scheduled monitoring is enabled and the last check result. |
| `check now` | Queue one read-only check, including while paused. |
| `pause` / `resume` | Disable or restore scheduled checks. |
| `/cancel` | Cancel the active check or the oldest waiting check. Use `/cancel <run_id>` to select a run. |

Press **Ctrl+C** to stop the monitor. Restart it manually with `--monitor`. SQLite retains pause state and check history, and Chromium reuses a saved Doctorim sign-in while it is valid.

The monitor sends a scheduled Telegram report when the status changes. It remembers the last successfully sent scheduled status across restarts.

## Sign in through the monitor

If you left patient details blank, open the monitor's Chromium window, enter the details directly on Doctorim, and click the SMS request button. Send `check now` from the paired Telegram chat or wait for the next scheduled check so the monitor can recognize the code screen. With both local details configured, the monitor can request the code when the verified sign-in form appears.

When the bot says **Doctorim sent an SMS**, send the six digits in the paired chat. You can use the reply composer or send the digits as a regular message after the prompt. The monitor verifies the browser session, submits the code to Doctorim, and resumes the interrupted check after Doctorim verifies the sign-in. If Doctorim rejects the code and the challenge is still active, send the correct code in the same chat. Without Telegram, finish sign-in manually in Chromium.

If the monitor restarts while waiting for a code, the old prompt expires. Start from the sign-in form in the new browser session and use the new prompt. Do not put patient identifiers, phone numbers, or codes in issue reports or logs.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Chromium is missing or fails to launch | Run `.venv/bin/playwright install chromium` with the same virtual environment. On supported Linux distributions, use `--with-deps` if system libraries are missing. Start the monitor from a graphical session. |
| The browser profile is already in use | Stop other Doctorim Booker processes using that profile. To run a separate browser check, choose a separate `DOCTORIM_BROWSER_PROFILE`. |
| Telegram reports a polling conflict | Stop the running monitor before pairing. Use one poller per bot token. |
| The monitor starts but scheduled checks are paused | Send `resume` in the paired chat. Pause state persists in SQLite. |
| An SMS message is ignored after a restart | Wait for the new prompt in the first paired chat, then send that challenge’s six digits. |
| Source edits are missing when you run the CLI | Reinstall with `uv pip install --python .venv/bin/python .`, or use the editable installation below. |

## Develop and test

Read [AGENTS.md](AGENTS.md), the [project specification](.codex/spec/doctorim-booker.md), and the [task index](.codex/task/README.md) before changing code. Runtime and queue code lives in [`src/doctorim_booker/main.py`](src/doctorim_booker/main.py), graph and SQLite state in [`graph.py`](src/doctorim_booker/graph.py), Telegram integration in [`telegram.py`](src/doctorim_booker/telegram.py), and Playwright integration in [`mcp_servers/browser.py`](src/doctorim_booker/mcp_servers/browser.py). `doctorim_watch.py` is the standalone reference for the observed site controls.

Install the package in editable mode to test source edits without rebuilding. The tests use fake browser and Telegram services and run without live credentials or a graphical session. Use live Doctorim only for read-only discovery.

```sh
uv pip install --python .venv/bin/python -e .
.venv/bin/python -m unittest discover -s tests
```

## Verification and booking limits

The offline integration exercises the scheduler, paired Telegram updates, model intent parsing, the SMS interrupt and reply, same-thread resume, pause, and cancellation with controlled services. A live dry run with the saved profile reached Doctorim's sign-in form and reported `login_required`. The existing standalone watcher previously reached Doctorim's explicit no-slots screen on the correct route. Keep `doctorim_watch.py` available while an authenticated run with the new monitor is still pending.

The earliest-slot selector is tested against complete typed availability snapshots in `Asia/Jerusalem`. It does not turn an unknown or incomplete Doctorim screen into a booking candidate. An authenticated session with a real available slot is still needed to verify the live date, time, clinic, review, final action, and confirmation controls. The application has no final submission tool while that verification is pending.
