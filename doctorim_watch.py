#!/usr/bin/env python3
"""Monitor regular pediatric appointments with Dr. Moshe Haytzik on Doctorim.

Install: python3 -m pip install playwright && python3 -m playwright install chromium
Run:     python3 doctorim_watch.py
Sign in with your SMS code in the browser that opens. Keep that window open.
Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for optional phone alerts.
"""

import argparse
import json
import logging
import os
import re
import time
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright


BOOKING_URL = "https://www.doctorim.co.il" + quote(
    "/doctor-16237/דר-משה-חייציק/אף-אוזן-גרון"
) + "?status=appoint&mmb=2"
CHECK_INTERVAL = 300
STEP_TIMEOUT_MS = 20_000
SIGN_IN_TIMEOUT_MS = 300_000
NO_APPOINTMENTS = "#question_NoFreeAppoints"


def send_telegram(token, chat_id, message):
    data = urlencode({"chat_id": chat_id, "text": message}).encode("utf-8")
    request = Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
    except (OSError, ValueError) as error:
        # Never log the original exception because the request URL includes the token.
        status = getattr(error, "code", None)
        reason = f"HTTP {status}" if status is not None else type(error).__name__
        raise RuntimeError(f"שליחת התראת Telegram נכשלה ({reason})") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError("Telegram לא אישר את שליחת ההודעה")


def has_no_appointments(page):
    """Check whether Doctorim explicitly reports no appointments."""
    page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
    widget = page.locator(".odoro-widget")
    start = widget.get_by_role("button", name="קביעת תור", exact=True)
    sms = page.get_by_role("button", name="שלחו לי קוד לנייד", exact=True)
    start.or_(sms).first.wait_for(timeout=STEP_TIMEOUT_MS)
    if sms.is_visible():
        logging.info("דוקתורים דורש התחברות. השלימו אימות SMS בחלון שנפתח.")
        page.bring_to_front()
    start.click(timeout=SIGN_IN_TIMEOUT_MS)
    widget.get_by_role("button", name="קופת חולים מכבי", exact=True).click(timeout=STEP_TIMEOUT_MS)

    eligibility = widget.locator("#question_ZakautMessageBlock:visible, #question_Age:visible")
    eligibility.first.wait_for(timeout=STEP_TIMEOUT_MS)
    if widget.locator("#question_ZakautMessageBlock").is_visible():
        widget.get_by_role("button", name="להמשך", exact=True).click(timeout=STEP_TIMEOUT_MS)
    widget.get_by_role("button", name="מתחת לגיל 18", exact=True).click(timeout=STEP_TIMEOUT_MS)
    regular = widget.get_by_role("button", name="תור רגיל", exact=True)
    regular.click(timeout=STEP_TIMEOUT_MS)
    regular.wait_for(state="hidden", timeout=STEP_TIMEOUT_MS)
    widget.get_by_text("אנא המתן", exact=True).wait_for(state="hidden", timeout=STEP_TIMEOUT_MS)

    try:
        widget.locator(NO_APPOINTMENTS).wait_for(timeout=8_000)
    except BrowserTimeout:
        # A different result could be an available slot or an unexpected page.
        return False
    return True


def monitor(page, once, token, chat_id):
    while not page.is_closed():
        started_at = time.monotonic()
        try:
            no_appointments = has_no_appointments(page)
        except BrowserError as error:
            if page.is_closed():
                return 0
            logging.warning("בדיקת דוקתורים לא הושלמה (%s).", type(error).__name__)
            if once:
                return 1
        else:
            if not no_appointments:
                message = (
                    "מסך הזימון של ד״ר משה חייציק השתנה אחרי בחירת תור רגיל לילדים. "
                    "בדקו אם הופיע תור פנוי בחלון שנשאר פתוח.\n" + BOOKING_URL
                )
                print("\a" + message, flush=True)
                page.bring_to_front()
                if token:
                    try:
                        send_telegram(token, chat_id, message)
                    except RuntimeError as error:
                        logging.warning("%s", error)
                page.wait_for_event("close", timeout=0)
                return 0
            logging.info("אין תורים רגילים פנויים במסלול מכבי למטופלים מתחת לגיל 18.")
            if once:
                return 0

        # Wait between checks, but exit promptly if the user closes the browser.
        remaining_ms = max(1, round(1000 * (CHECK_INTERVAL - (time.monotonic() - started_at))))
        try:
            page.wait_for_event("close", timeout=remaining_ms)
        except BrowserTimeout:
            continue
        return 0
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run one check")
    mode.add_argument("--test-telegram", action="store_true", help="send a Telegram test message only")
    args = parser.parse_args()

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if bool(token) != bool(chat_id) or (args.test_telegram and not token):
        parser.error("Set both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for Telegram alerts")
    if token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        parser.error("TELEGRAM_BOT_TOKEN has an invalid format")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.test_telegram:
        try:
            send_telegram(token, chat_id, "הודעת בדיקה למעקב תורים לד״ר משה חייציק")
        except RuntimeError as error:
            logging.error("%s", error)
            return 1
        return 0

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        try:
            return monitor(browser.new_page(), args.once, token, chat_id)
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
