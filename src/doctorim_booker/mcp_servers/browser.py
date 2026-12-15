"""Doctorim availability and login over a long-lived stdio MCP session."""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, time
from typing import Literal
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from mcp.server.fastmcp import Context, FastMCP
from playwright.async_api import Error as BrowserError
from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as BrowserTimeout
from playwright.async_api import async_playwright
from pydantic import BaseModel

from ..config import LoginCredentials


# The standalone watcher uses this booking route and widget.
BOOKING_URL = "https://www.doctorim.co.il" + quote(
    "/doctor-16237/דר-משה-חייציק/אף-אוזן-גרון"
) + "?status=appoint&mmb=2"
STEP_TIMEOUT_MS = 20_000
SMS_CODE_FIELD_TIMEOUT_MS = 60_000
RESULT_TIMEOUT_MS = 8_000
CHALLENGE_SECONDS = 300
LOGIN_FORM = 'form:has(input[name="passport"][type="number"]):has(input[name="phone"][type="tel"])'
CODE_FORM = "form.JS-otp-code-form"
SEND_SMS = "שלחו לי קוד לנייד"
INVALID_CODE = re.compile(
    r"קוד\s+(?:(?:ה?אימות|שהוזן)\s+)?(?:שגוי|לא תקין|לא נכון|אינו תקין|אינו נכון)"
)

AvailabilityStatus = Literal["login_required", "no_slots", "unknown_screen", "error"]
Evidence = Literal[
    "doctorim_login_form",
    "no_free_appointments",
    "unexpected_page",
    "eligibility_notice",
    "unrecognized_availability",
    "browser_timeout",
    "browser_failure",
]


class AvailabilityResult(BaseModel):
    status: AvailabilityStatus | Literal["otp_required"]
    evidence: Evidence | Literal["verified_code_form"]
    browser_session_id: str
    challenge_id: str | None = None
    expires_at: float | None = None


LoginStatus = Literal["login_required", "otp_required", "authenticated", "invalid_code",
                      "cancelled", "unknown_screen", "error"]
LoginEvidence = Literal["doctorim_login_form", "verified_code_form", "verified_booking_flow",
                        "rejected_code", "challenge_cancelled", "challenge_expired",
                        "unexpected_page", "browser_timeout", "browser_failure",
                        "sms_wrong_route", "sms_field_missing", "sms_field_unavailable", "sms_confirm_missing",
                        "challenge_mismatch", "invalid_code_format"]


class LoginResult(BaseModel):
    status: LoginStatus
    evidence: LoginEvidence
    browser_session_id: str
    challenge_id: str | None = None
    expires_at: float | None = None


@dataclass
class LoginAttempt:
    challenge_id: str
    sms_requested: bool = False
    code_path: str | None = None
    deadline: float | None = None
    expires_at: float | None = None
    invalidated: bool = False


class BrowserSession:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.session_id = uuid4().hex
        self._lock = asyncio.Lock()
        self._login: LoginAttempt | None = None

    def result(self, status: AvailabilityStatus, evidence: Evidence) -> AvailabilityResult:
        return AvailabilityResult(
            status=status, evidence=evidence, browser_session_id=self.session_id
        )

    def on_doctorim(self) -> bool:
        url = urlsplit(self.page.url)
        return (url.scheme, url.netloc) == ("https", "www.doctorim.co.il")

    def on_booking_route(self) -> bool:
        return (
            self.on_doctorim()
            and unquote(urlsplit(self.page.url).path).rstrip("/") == unquote(urlsplit(BOOKING_URL).path)
        )

    def _on_code_route(self, attempt: LoginAttempt) -> bool:
        if not self.on_doctorim():
            return False
        if attempt.code_path is not None:
            return urlsplit(self.page.url).path == attempt.code_path
        return attempt.sms_requested or self.on_booking_route()

    @property
    def _login_form(self) -> Locator:
        return self.page.locator(LOGIN_FORM)

    @property
    def _code_input(self) -> Locator:
        return self.page.locator(CODE_FORM).locator("input.JS-otp-code-field")

    @property
    def _confirm_code(self) -> Locator:
        return self.page.locator(CODE_FORM).locator(".JS-otp-code-submit")

    @property
    def _start_booking(self) -> Locator:
        return self.page.locator(".odoro-widget").get_by_role("button", name="קביעת תור", exact=True)

    @property
    def _maccabi(self) -> Locator:
        return self.page.locator(".odoro-widget").get_by_role("button", name="קופת חולים מכבי", exact=True)

    async def _login_visible(self) -> bool:
        return (
            self.on_booking_route()
            and await self._login_form.get_by_role("button", name=SEND_SMS, exact=True).is_visible()
            and await self._login_form.locator('input[name="passport"]').is_visible()
            and await self._login_form.locator('input[name="phone"]').is_visible()
        )

    async def _code_ready(self, attempt: LoginAttempt) -> bool:
        return (
            self._on_code_route(attempt)
            and await self._code_input.is_visible()
            and await self._code_input.is_enabled(timeout=STEP_TIMEOUT_MS)
            and await self._code_input.is_editable(timeout=STEP_TIMEOUT_MS)
            and await self._confirm_code.is_visible()
        )

    def _login_result(self, status: LoginStatus, evidence: LoginEvidence) -> LoginResult:
        attempt = self._login
        if status not in ("otp_required", "invalid_code"):
            attempt = None
        return LoginResult(
            status=status, evidence=evidence, browser_session_id=self.session_id,
            challenge_id=attempt.challenge_id if attempt is not None else None,
            expires_at=attempt.expires_at if attempt is not None else None,
        )

    def _observe_login_form(self) -> None:
        if self._login is None:
            self._login = LoginAttempt(uuid4().hex)
        elif self._login.deadline is not None:
            self._login.invalidated = True

    async def _observe_login(self) -> LoginResult:
        attempt = self._login
        if attempt is not None and self._on_code_route(attempt) and await self._code_input.is_visible():
            code_path = urlsplit(self.page.url).path
            if not await self._code_ready(attempt):
                return self._login_result("unknown_screen", "sms_field_unavailable")
            if not self._on_code_route(attempt) or urlsplit(self.page.url).path != code_path:
                return self._login_result("unknown_screen", "sms_wrong_route")
            if attempt.invalidated or (attempt.deadline is not None and monotonic() >= attempt.deadline):
                return self._login_result("unknown_screen", "challenge_expired")
            if attempt.deadline is None:
                attempt.sms_requested = True
                attempt.code_path = code_path
                attempt.deadline = monotonic() + CHALLENGE_SECONDS
                attempt.expires_at = time() + CHALLENGE_SECONDS
            return self._login_result("otp_required", "verified_code_form")
        if not self.on_booking_route() or await self._code_input.is_visible():
            return self._login_result("unknown_screen", "unexpected_page")
        if await self._login_visible():
            self._observe_login_form()
            return self._login_result("login_required", "doctorim_login_form")
        if await self._start_booking.is_visible() and not await self._maccabi.is_visible():
            await self.click(self._start_booking)
            await self._maccabi.wait_for(timeout=STEP_TIMEOUT_MS)
        if self.on_booking_route() and await self._maccabi.is_visible():
            if not await self._login_visible() and not await self._code_input.is_visible():
                self._login = None
                return self._login_result("authenticated", "verified_booking_flow")
        return self._login_result("unknown_screen", "unexpected_page")

    async def _run_login(self, operation: Callable[[], Awaitable[LoginResult]]) -> LoginResult:
        async with self._lock:
            try:
                return await operation()
            # Playwright errors can contain input values. Return only a fixed category.
            except BrowserTimeout:
                return self._login_result("error", "browser_timeout")
            except BrowserError:
                return self._login_result("error", "browser_failure")

    async def prepare_login(self, credentials: LoginCredentials | None = None) -> LoginResult:
        return await self._run_login(lambda: self._prepare_login(credentials))

    async def _prepare_login(self, credentials: LoginCredentials | None) -> LoginResult:
        login = self._login_form.get_by_role("button", name=SEND_SMS, exact=True)
        if self.page.url == "about:blank":
            await self.page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
            await login.or_(self._start_booking).filter(visible=True).first.wait_for(
                timeout=STEP_TIMEOUT_MS,
            )
        result = await self._observe_login()
        attempt = self._login
        if (
            credentials is None or result.status != "login_required" or attempt is None
            or attempt.sms_requested or attempt.invalidated
        ):
            return result

        passport = await self._login_form.locator('input[name="passport"]').element_handle(
            timeout=STEP_TIMEOUT_MS,
        )
        phone = await self._login_form.locator('input[name="phone"]').element_handle(
            timeout=STEP_TIMEOUT_MS,
        )
        send = await login.element_handle(timeout=STEP_TIMEOUT_MS)
        if not self.on_booking_route():
            return self._login_result("unknown_screen", "unexpected_page")
        await passport.fill(credentials.patient_id, timeout=STEP_TIMEOUT_MS)
        if not self.on_booking_route():
            return self._login_result("unknown_screen", "unexpected_page")
        await phone.fill(credentials.phone, timeout=STEP_TIMEOUT_MS)
        if not self.on_booking_route():
            return self._login_result("unknown_screen", "unexpected_page")
        # Record dispatch before clicking, including ambiguous browser failures.
        attempt.sms_requested = True
        try:
            await send.click(timeout=STEP_TIMEOUT_MS)
        except BrowserTimeout:
            # The click may have dispatched before Playwright's navigation wait timed out.
            pass
        try:
            await self._code_input.wait_for(timeout=SMS_CODE_FIELD_TIMEOUT_MS)
        except BrowserTimeout:
            evidence = "sms_field_missing" if self._on_code_route(attempt) else "sms_wrong_route"
            return self._login_result("error", evidence)
        if not self._on_code_route(attempt):
            return self._login_result("unknown_screen", "sms_wrong_route")
        try:
            await self._confirm_code.wait_for(timeout=STEP_TIMEOUT_MS)
        except BrowserTimeout:
            evidence = "sms_confirm_missing" if self._on_code_route(attempt) else "sms_wrong_route"
            return self._login_result("error", evidence)
        return await self._observe_login()

    async def verify_login(self) -> LoginResult:
        return await self._run_login(self._observe_login)

    def _owns_challenge(self, browser_session_id: str, challenge_id: str) -> bool:
        return (
            browser_session_id == self.session_id
            and self._login is not None
            and self._login.challenge_id == challenge_id
        )

    async def submit_login_code(self, browser_session_id: str, challenge_id: str, code: str) -> LoginResult:
        return await self._run_login(lambda: self._submit_login_code(browser_session_id, challenge_id, code))

    async def _submit_login_code(self, browser_session_id: str, challenge_id: str, code: str) -> LoginResult:
        if not self._owns_challenge(browser_session_id, challenge_id):
            return self._login_result("error", "challenge_mismatch")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]+", code):
            return self._login_result("error", "invalid_code_format")

        attempt = self._login
        if attempt.deadline is None or attempt.invalidated or monotonic() >= attempt.deadline:
            return self._login_result("unknown_screen", "challenge_expired")
        if not await self._code_ready(attempt):
            return self._login_result("unknown_screen", "unexpected_page")
        # Element handles stay bound to this form if the page navigates during submission.
        code_input = await self._code_input.element_handle(timeout=STEP_TIMEOUT_MS)
        confirm = await self._confirm_code.element_handle(timeout=STEP_TIMEOUT_MS)
        if not self._on_code_route(attempt) or monotonic() >= attempt.deadline:
            return self._login_result("unknown_screen", "unexpected_page")
        await code_input.fill(code, timeout=STEP_TIMEOUT_MS)
        if not self._on_code_route(attempt) or monotonic() >= attempt.deadline:
            return self._login_result("unknown_screen", "unexpected_page")
        await confirm.click(timeout=STEP_TIMEOUT_MS)

        invalid = self.page.get_by_text(INVALID_CODE).filter(visible=True)
        login = self._login_form.get_by_role("button", name=SEND_SMS, exact=True)
        await self._start_booking.or_(self._maccabi).or_(invalid).or_(login).filter(
            visible=True,
        ).first.wait_for(timeout=STEP_TIMEOUT_MS)
        result = await self._observe_login()
        if result.status == "otp_required" and await invalid.is_visible():
            return self._login_result("invalid_code", "rejected_code")
        return result

    async def cancel_login(self, browser_session_id: str, challenge_id: str) -> LoginResult:
        return await self._run_login(lambda: self._cancel_login(browser_session_id, challenge_id))

    async def _cancel_login(self, browser_session_id: str, challenge_id: str) -> LoginResult:
        if not self._owns_challenge(browser_session_id, challenge_id):
            return self._login_result("error", "challenge_mismatch")
        self._login = None
        await self.page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
        return self._login_result("cancelled", "challenge_cancelled")

    async def click(self, control: Locator) -> None:
        if not self.on_doctorim():
            raise BrowserError("Unexpected origin")
        await control.click(timeout=STEP_TIMEOUT_MS)

    async def check_availability(self, *, runtime_auth: bool = False) -> AvailabilityResult:
        async with self._lock:
            try:
                return await self._check(runtime_auth=runtime_auth)
            except BrowserTimeout:
                return self.result("error", "browser_timeout")
            except BrowserError:
                return self.result("error", "browser_failure")

    async def _check(self, *, runtime_auth: bool) -> AvailabilityResult:
        page = self.page
        widget = page.locator(".odoro-widget")
        login = page.get_by_role("button", name=SEND_SMS, exact=True)
        code = self._code_input
        start = widget.get_by_role("button", name="קביעת תור", exact=True)

        attempt = self._login
        # Preserve an SMS form reached by this session's sign-in.
        login_in_progress = (self.on_booking_route() and (await login.is_visible() or await code.is_visible())) or (
            attempt is not None and self._on_code_route(attempt) and await code.is_visible()
        )
        if attempt and attempt.sms_requested and not (
            login_in_progress or (self.on_booking_route() and await start.is_visible())
        ):
            return self.result("unknown_screen", "unexpected_page")
        if not login_in_progress:
            await page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)

        try:
            await start.or_(login).or_(code).filter(visible=True).first.wait_for(
                timeout=STEP_TIMEOUT_MS
            )
        except BrowserTimeout:
            return self.result("unknown_screen", "unexpected_page")

        if not self.on_doctorim():
            return self.result("unknown_screen", "unexpected_page")
        if await code.is_visible():
            if runtime_auth:
                observed = await self._observe_login()
                if observed.status == "otp_required":
                    return AvailabilityResult(
                        status="otp_required", evidence="verified_code_form",
                        browser_session_id=self.session_id, challenge_id=observed.challenge_id,
                        expires_at=observed.expires_at,
                    )
            return self.result("unknown_screen", "unexpected_page")
        if not self.on_booking_route():
            return self.result("unknown_screen", "unexpected_page")
        if await login.is_visible():
            if await self._login_visible():
                self._observe_login_form()
            return self.result("login_required", "doctorim_login_form")

        await self.click(start)
        await self.click(widget.get_by_role("button", name="קופת חולים מכבי", exact=True))
        self._login = None

        eligibility = widget.locator("#question_ZakautMessageBlock")
        age = widget.locator("#question_Age")
        await eligibility.or_(age).filter(visible=True).first.wait_for(timeout=STEP_TIMEOUT_MS)
        if await eligibility.is_visible():
            proceed = widget.get_by_role("button", name="להמשך", exact=True)
            if not await proceed.is_visible() or not await proceed.is_enabled():
                return self.result("unknown_screen", "eligibility_notice")
            await self.click(proceed)

        under_18 = widget.get_by_role("button", name="מתחת לגיל 18", exact=True)
        try:
            await under_18.wait_for(timeout=STEP_TIMEOUT_MS)
        except BrowserTimeout:
            return self.result("unknown_screen", "eligibility_notice")
        await self.click(under_18)

        regular = widget.get_by_role("button", name="תור רגיל", exact=True)
        await self.click(regular)
        await regular.wait_for(state="hidden", timeout=STEP_TIMEOUT_MS)
        await widget.get_by_text("אנא המתן", exact=True).wait_for(
            state="hidden", timeout=STEP_TIMEOUT_MS
        )
        try:
            await widget.locator("#question_NoFreeAppoints").wait_for(timeout=RESULT_TIMEOUT_MS)
        except BrowserTimeout:
            return self.result("unknown_screen", "unrecognized_availability")
        if not self.on_doctorim():
            return self.result("unknown_screen", "unexpected_page")
        return self.result("no_slots", "no_free_appointments")


@asynccontextmanager
async def open_browser(profile: Path) -> AsyncIterator[BrowserSession]:
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(profile, headless=False)
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            yield BrowserSession(page)
        finally:
            await context.close()


def create_server(
    session_factory: Callable[[], AbstractAsyncContextManager[BrowserSession]],
    *, runtime_auth: bool = False, credentials: LoginCredentials | None = None,
) -> FastMCP:
    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[BrowserSession]:
        async with session_factory() as session:
            yield session

    server = FastMCP("Doctorim Browser", lifespan=lifespan)

    @server.tool()
    async def check_availability(ctx: Context) -> AvailabilityResult:
        """Check regular Maccabi pediatric appointment availability for Dr. Moshe Haytzik."""
        session: BrowserSession = ctx.request_context.lifespan_context
        return await session.check_availability(runtime_auth=runtime_auth)

    @server.tool()
    async def prepare_login(ctx: Context) -> LoginResult:
        """Open Doctorim sign-in and inspect its current login state."""
        session: BrowserSession = ctx.request_context.lifespan_context
        return await session.prepare_login(credentials if runtime_auth else None)

    @server.tool()
    async def verify_login(ctx: Context) -> LoginResult:
        """Verify the current Doctorim browser login or SMS challenge."""
        session: BrowserSession = ctx.request_context.lifespan_context
        return await session.verify_login()

    if runtime_auth:
        @server.tool()
        async def submit_login_code(
            ctx: Context, browser_session_id: object = None, challenge_id: object = None,
            code: object = None,
        ) -> LoginResult:
            """Submit a code for the runtime's active Doctorim challenge."""
            session: BrowserSession = ctx.request_context.lifespan_context
            # Validate here so schema diagnostics cannot echo malformed secret arguments.
            if not isinstance(browser_session_id, str) or not isinstance(challenge_id, str):
                return session._login_result("error", "challenge_mismatch")
            if not isinstance(code, str):
                return session._login_result("error", "invalid_code_format")
            return await session.submit_login_code(browser_session_id, challenge_id, code)

        @server.tool()
        async def cancel_login(browser_session_id: str, challenge_id: str, ctx: Context) -> LoginResult:
            """Release the runtime's Doctorim challenge and return to the booking page."""
            session: BrowserSession = ctx.request_context.lifespan_context
            return await session.cancel_login(browser_session_id, challenge_id)

    return server


async def check_once(profile: Path) -> AvailabilityResult:
    try:
        async with open_browser(profile) as session:
            return await session.check_availability()
    except BrowserError:
        return AvailabilityResult(
            status="error", evidence="browser_failure", browser_session_id=uuid4().hex
        )


def main() -> None:
    import argparse

    from doctorim_booker.config import ConfigError, load_login_credentials, load_settings

    parser = argparse.ArgumentParser(description="Serve Doctorim availability over MCP stdio")
    parser.add_argument("--runtime-auth", action="store_true", help="enable the runtime-only login tools")
    args = parser.parse_args()
    try:
        settings = load_settings()
        credentials = load_login_credentials() if args.runtime_auth else None
    except ConfigError as error:
        parser.error(str(error))
    try:
        create_server(
            lambda: open_browser(settings.browser_profile),
            runtime_auth=args.runtime_auth, credentials=credentials,
        ).run(transport="stdio")
    except BrowserError:
        parser.exit(1, "Could not open Chromium. Verify Playwright Chromium, the display, and the profile.\n")


if __name__ == "__main__":
    main()
