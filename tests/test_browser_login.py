import asyncio
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from doctorim_booker.config import LoginCredentials
from doctorim_booker.mcp_servers.browser import BOOKING_URL, BrowserSession, create_server


CODE = "937281"
CREDENTIALS = LoginCredentials("111222333", "0500000000")


class LoginLocator:
    def __init__(self, page, *names):
        self.page = page
        self.names = names

    def locator(self, selector):
        return self.page.locator(selector)

    def get_by_role(self, role, *, name, exact):
        return self.page.get_by_role(role, name=name, exact=exact)

    def or_(self, other):
        return LoginLocator(self.page, *self.names, *other.names)

    def filter(self, *, visible):
        return self

    @property
    def first(self):
        return self

    async def is_visible(self):
        return any(name in self.page.screens[self.page.screen] for name in self.names)

    async def is_enabled(self, *, timeout):
        return await self.is_visible() and self.names[0] not in self.page.disabled

    async def is_editable(self, *, timeout):
        return await self.is_enabled(timeout=timeout)

    async def wait_for(self, *, timeout):
        self.page.waits.append((self.names, timeout))
        if not await self.is_visible():
            raise BrowserTimeout("fake browser timeout")

    async def element_handle(self, *, timeout):
        await self.wait_for(timeout=timeout)
        return self

    async def fill(self, value, *, timeout):
        await self.wait_for(timeout=timeout)
        if self.page.fail_fill:
            raise BrowserError(f"private message {value}")
        self.page.filled.append(self.names[0])

    async def click(self, *, timeout):
        await self.wait_for(timeout=timeout)
        (name,) = self.names
        self.page.clicks.append(name)
        if name == "שלחו לי קוד לנייד":
            self.page.screen = self.page.after_request
            if self.page.request_url is not None:
                self.page.url = self.page.request_url
            if self.page.request_click_times_out:
                raise BrowserTimeout("fake timeout after navigation")
        elif name == ".JS-otp-code-submit":
            self.page.screen = self.page.after_code
            if self.page.screen == "start":
                self.page.url = BOOKING_URL
        elif name == "קביעת תור":
            self.page.screen = self.page.after_start


class LoginPage:
    screens = {
        "login": {"שלחו לי קוד לנייד", 'input[name="passport"]', 'input[name="phone"]'},
        "code": {"input.JS-otp-code-field", ".JS-otp-code-submit"},
        "invalid": {"input.JS-otp-code-field", ".JS-otp-code-submit", "invalid_code_notice"},
        "code_without_confirm": {"input.JS-otp-code-field"},
        "start": {"קביעת תור"},
        "maccabi": {"קופת חולים מכבי"},
        "unknown": set(),
    }

    def __init__(self):
        self.url = "about:blank"
        self.screen = "unknown"
        self.after_request = "code"
        self.after_code = "start"
        self.after_start = "maccabi"
        self.fail_fill = False
        self.request_click_times_out = False
        self.request_url = None
        self.disabled = set()
        self.filled = []
        self.clicks = []
        self.waits = []

    def locator(self, selector):
        return LoginLocator(self, selector)

    def get_by_role(self, role, *, name, exact):
        return LoginLocator(self, name)

    def get_by_text(self, pattern):
        if not pattern.search("קוד האימות שגוי"):
            raise AssertionError("expected pattern for an explicit code rejection")
        return LoginLocator(self, "invalid_code_notice")

    async def goto(self, url, *, wait_until, timeout):
        if url != BOOKING_URL:
            raise AssertionError("unexpected login URL")
        self.url = url
        self.screen = "login"


class BrowserLoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_login_reuses_window_and_deadline(self):
        page = LoginPage()
        session = BrowserSession(page)
        initial = await session.prepare_login()
        self.assertEqual(initial.status, "login_required")
        self.assertEqual(page.clicks, [])
        page.screen = "code"
        challenge = await session.verify_login()
        self.assertEqual(challenge.status, "otp_required")
        self.assertEqual(challenge, await session.prepare_login())
        self.assertEqual(await session.verify_login(), challenge)

        page.after_code = "invalid"
        invalid = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
        self.assertEqual(invalid.status, "invalid_code")
        self.assertEqual(invalid.challenge_id, challenge.challenge_id)
        self.assertEqual(invalid.expires_at, challenge.expires_at)

        page.after_code = "start"
        verified = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
        self.assertEqual(verified.status, "authenticated")
        self.assertEqual(verified.evidence, "verified_booking_flow")
        self.assertEqual(verified.browser_session_id, challenge.browser_session_id)
        self.assertIsNone(verified.expires_at)
        self.assertEqual(page.clicks, [".JS-otp-code-submit", ".JS-otp-code-submit", "קביעת תור"])
        replay = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
        self.assertEqual(replay.evidence, "challenge_mismatch")

    async def test_automatic_request_is_serialized_and_sent_once(self):
        page = LoginPage()
        session = BrowserSession(page)
        first, second = await asyncio.gather(
            session.prepare_login(CREDENTIALS), session.prepare_login(CREDENTIALS),
        )
        self.assertEqual(first.status, "otp_required")
        self.assertEqual(second, first)
        observed = await session.check_availability(runtime_auth=True)
        self.assertEqual((observed.status, observed.challenge_id), ("otp_required", first.challenge_id))
        self.assertEqual(page.clicks, ["שלחו לי קוד לנייד"])
        self.assertEqual(page.filled, ['input[name="passport"]', 'input[name="phone"]'])

    async def test_request_timeout_never_creates_challenge_or_retries_sms(self):
        page = LoginPage()
        page.after_request = "login"
        session = BrowserSession(page)
        timeout = await session.prepare_login(CREDENTIALS)
        self.assertEqual((timeout.status, timeout.evidence), ("error", "sms_field_missing"))
        self.assertIn((("input.JS-otp-code-field",), 60_000), page.waits)
        self.assertIsNone(timeout.challenge_id)
        self.assertEqual((await session.prepare_login(CREDENTIALS)).status, "login_required")
        self.assertEqual(page.clicks, ["שלחו לי קוד לנייד"])

    async def test_automatic_request_recovers_when_click_times_out_after_navigation(self):
        page = LoginPage()
        page.request_click_times_out = True
        session = BrowserSession(page)
        self.assertEqual((await session.prepare_login(CREDENTIALS)).status, "otp_required")
        self.assertEqual(page.clicks, ["שלחו לי קוד לנייד"])

    async def test_code_screen_without_confirm_reports_missing_control(self):
        page = LoginPage()
        page.after_request = "code_without_confirm"
        result = await BrowserSession(page).prepare_login(CREDENTIALS)
        self.assertEqual(result.evidence, "sms_confirm_missing")
        self.assertIsNone(result.challenge_id)

    async def test_same_origin_sms_redirect_stays_bound_to_its_path(self):
        page = LoginPage()
        page.request_url = "https://www.doctorim.co.il/sms-fixture"
        session = BrowserSession(page)
        challenge = await session.prepare_login(CREDENTIALS)
        self.assertEqual(challenge.status, "otp_required")
        self.assertEqual((await session.check_availability(runtime_auth=True)).challenge_id, challenge.challenge_id)

        page.url = "https://www.doctorim.co.il/different-fixture"
        result = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
        self.assertEqual(result.status, "unknown_screen")
        self.assertNotIn("input.JS-otp-code-field", page.filled)

        page.url = page.request_url
        result = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
        self.assertEqual(result.status, "authenticated")

    async def test_sms_redirect_to_a_different_origin_is_rejected(self):
        page = LoginPage()
        page.request_url = "https://example.invalid/sms-fixture"
        session = BrowserSession(page)
        result = await session.prepare_login(CREDENTIALS)
        self.assertEqual((result.status, result.evidence), ("unknown_screen", "sms_wrong_route"))
        self.assertIsNone(result.challenge_id)

    async def test_only_expected_editable_code_form_can_create_challenge(self):
        page = LoginPage()
        session = BrowserSession(page)
        page.url, page.screen = BOOKING_URL, "code"
        self.assertEqual((await session.verify_login()).status, "unknown_screen")
        page.screen = "login"
        self.assertEqual((await session.prepare_login()).status, "login_required")
        page.screen = "unknown"
        self.assertEqual((await session.verify_login()).status, "unknown_screen")
        page.screen = "code"
        page.disabled.add("input.JS-otp-code-field")
        self.assertEqual((await session.verify_login()).status, "unknown_screen")
        page.disabled.clear()
        page.url = BOOKING_URL.replace("16237", "11111")
        self.assertEqual((await session.verify_login()).status, "unknown_screen")
        page.url = BOOKING_URL.replace("www.doctorim.co.il", "example.invalid")
        self.assertEqual((await session.verify_login()).status, "unknown_screen")
        self.assertEqual(page.filled, [])

    async def test_wrong_session_expired_challenge_and_browser_errors_do_not_leak_code(self):
        page = LoginPage()
        session = BrowserSession(page)
        with patch("doctorim_booker.mcp_servers.browser.monotonic", return_value=100):
            challenge = await session.prepare_login(CREDENTIALS)
            other = BrowserSession(page)
            wrong = await other.submit_login_code(session.session_id, challenge.challenge_id, CODE)
            self.assertEqual(wrong.evidence, "challenge_mismatch")
            wrong = await session.submit_login_code(session.session_id, "previous-challenge", CODE)
            self.assertEqual(wrong.evidence, "challenge_mismatch")
            page.fail_fill = True
            failure = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
            self.assertEqual(failure.evidence, "browser_failure")
            self.assertNotIn(CODE, failure.model_dump_json())
        with patch("doctorim_booker.mcp_servers.browser.monotonic", return_value=1000):
            expired = await session.submit_login_code(session.session_id, challenge.challenge_id, CODE)
            self.assertEqual(expired.evidence, "challenge_expired")
            self.assertNotEqual((await session.prepare_login(CREDENTIALS)).status, "otp_required")
        self.assertEqual(page.clicks, ["שלחו לי קוד לנייד"])

    async def test_cancel_releases_challenge_and_cannot_reuse_old_id(self):
        page = LoginPage()
        session = BrowserSession(page)
        first = await session.prepare_login(CREDENTIALS)
        cancelled = await session.cancel_login(session.session_id, first.challenge_id)
        self.assertEqual(cancelled.status, "cancelled")
        second = await session.prepare_login(CREDENTIALS)
        self.assertNotEqual(first.challenge_id, second.challenge_id)
        stale = await session.submit_login_code(session.session_id, first.challenge_id, CODE)
        self.assertEqual(stale.evidence, "challenge_mismatch")

    async def test_public_start_button_alone_is_not_authenticated(self):
        page = LoginPage()
        page.url = BOOKING_URL
        page.screen = "start"
        page.after_start = "unknown"
        result = await BrowserSession(page).verify_login()
        self.assertEqual((result.status, result.evidence), ("error", "browser_timeout"))

    async def test_runtime_only_tools_over_stdio_mask_invalid_code_arguments(self):
        params = StdioServerParameters(
            command=sys.executable, args=[str(Path(__file__).resolve())],
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=10)) as client:
                await client.initialize()
                listed = await client.list_tools()
                self.assertEqual(
                    {tool.name for tool in listed.tools},
                    {"check_availability", "prepare_login", "verify_login", "submit_login_code", "cancel_login"},
                )
                prepared = (await client.call_tool("prepare_login", {})).structuredContent
                ids = {"browser_session_id": prepared["browser_session_id"], "challenge_id": prepared["challenge_id"]}
                self.assertEqual(prepared["status"], "otp_required")
                malformed = await client.call_tool("submit_login_code", {**ids, "code": {"private": CODE}})
                self.assertNotIn(CODE, malformed.model_dump_json())
                self.assertEqual(malformed.structuredContent["evidence"], "invalid_code_format")
                verified = await client.call_tool("submit_login_code", {**ids, "code": CODE})
                self.assertNotIn(CODE, verified.model_dump_json())
                self.assertEqual(verified.structuredContent["status"], "authenticated")


if __name__ == "__main__":
    @asynccontextmanager
    async def fake_session():
        yield BrowserSession(LoginPage())

    create_server(fake_session, runtime_auth=True, credentials=CREDENTIALS).run(transport="stdio")
